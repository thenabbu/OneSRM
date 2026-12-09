"""Sending side: pywebpush behind one bounded pool per tick.

No module-level state that outlives a request (serverless rule): the pool
is created and drained inside send_batch(). Every push is an encrypted
RFC 8291 POST with VAPID (RFC 8292) to the subscription endpoint; this
module never logs the endpoint itself — callers hash it.
"""
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

from pywebpush import WebPushException, webpush

log = logging.getLogger("onesrm.push")

SEND_TIMEOUT = 5.0          # seconds per push-service POST
DEFAULT_WORKERS = 8         # matches gunicorn --threads 8; period-boundary burst

# audit run-1 (#4): mirrors app._push_endpoint_allowed — second-order guard so
# a row stored before the allowlist (or an endpoint rebinding) can never aim
# the server at an arbitrary https target.
_PUSH_HOST_SUFFIXES = ("fcm.googleapis.com", "web.push.apple.com",
                       "updates.push.services.mozilla.com")


def _destination_ok(endpoint):
    from urllib.parse import urlparse
    host = (urlparse(endpoint).hostname or "").lower()
    return any(host == s or host.endswith("." + s) for s in _PUSH_HOST_SUFFIXES)


def _run_one(job, deadline):
    # audit run-1 (#11): the deadline is enforced at DEQUEUE too — queued jobs
    # used to start after it and only the submit loop checked (docstring
    # promised "no send STARTS after deadline"). Deferred to the next tick.
    if time.monotonic() > deadline:
        job["outcome"] = {"ok": False, "reason": "deadline"}
        return job
    return send_one(job)


def send_one(job):
    """One push. `job` = {sub: subscription row, payload: dict, ttl: int, ...}.
    Returns the job with `outcome` attached: {ok, http_status, dead, retryable}."""
    t0 = time.monotonic()
    _send_one_inner(job)
    _record(job, time.monotonic() - t0)
    return job


def _record(job, seconds):
    """One delivery attempt into metrics. `outcome` is derived from the same
    dict the retry logic reads, so the dashboard can never disagree with what
    the retry path actually decided. No endpoint, no subscription hash — the
    labels are literal classes only."""
    from . import metrics
    out = job.get("outcome") or {}
    if out.get("ok"):
        cls = "ok"
    elif out.get("reason") == "deadline":
        cls = "deadline"
    elif out.get("dead"):
        cls = "dead"
    elif out.get("error"):
        cls = "error"
    else:
        cls = "retryable"
    metrics.inc("opensrm_push_send_total", outcome=cls)
    metrics.observe("opensrm_push_send_duration_seconds", seconds, outcome=cls)


def _send_one_inner(job):
    sub = job["sub"]
    if not _destination_ok(sub["endpoint"]):
        job["outcome"] = {"ok": False, "http_status": None, "dead": False,
                          "retryable": False, "error": "endpoint_not_allowed"}
        return job
    # RFC 8292 `sub` must be a URI: py_vapid 1.9.x strict-checks it and raises
    # "Missing 'sub'" BEFORE any HTTP when it's a bare email — a bare email in
    # the env burned 3 retries in prod on 2026-10-05. Idempotent + .env-safe.
    claim_sub = os.environ.get("VAPID_SUBJECT", "").strip()
    if claim_sub and not claim_sub.startswith(("mailto:", "https://")):
        claim_sub = "mailto:" + claim_sub
    try:
        resp = webpush(
            subscription_info={"endpoint": sub["endpoint"],
                               "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=json.dumps(job["payload"]),
            vapid_private_key=os.environ.get("VAPID_PRIVATE_KEY", ""),
            vapid_claims={"sub": claim_sub},
            ttl=int(job["ttl"]),
            headers={"Urgency": "high"},
            timeout=SEND_TIMEOUT)
        code = getattr(resp, "status_code", None)
        job["outcome"] = {"ok": bool(code and 200 <= code < 300), "http_status": code,
                          "dead": False, "retryable": not (code and 200 <= code < 300)}
    except WebPushException as ex:
        code = getattr(ex, "status_code", None)
        if code is None and ex.response is not None:
            code = ex.response.status_code
        # 404/410 = subscription is dead, delete it. Other 4xx won't improve
        # on retry (bad request/VAPID) — 5xx/429/timeouts are retryable.
        job["outcome"] = {"ok": False, "http_status": code,
                          "dead": code in (404, 410),
                          "retryable": code is None or code >= 500 or code == 429}
    except Exception as ex:  # timeout / DNS / connection reset — retryable
        job["outcome"] = {"ok": False, "http_status": None, "dead": False,
                          "retryable": True, "error": type(ex).__name__}
    return job


def send_batch(jobs, deadline, workers=DEFAULT_WORKERS):
    """Send `jobs` in a bounded pool; no send STARTS after `deadline`
    (time.monotonic) — whatever is still pending belongs to the next tick.
    Returns jobs with `outcome` attached (deadline-skips get reason=deadline)."""
    done, futures = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for job in jobs:
            if time.monotonic() > deadline:
                job["outcome"] = {"ok": False, "reason": "deadline"}
                done.append(job)
                continue
            futures.append(pool.submit(_run_one, job, deadline))
        for f in futures:
            done.append(f.result())
    return done
