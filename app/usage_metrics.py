"""Usage telemetry: which surfaces get used. Aggregate only.

Extracted from app/app.py (facade pump, cycle D). _track() is called from seven
places across the app, so it lives below them rather than inside the facade. The
retention prune runs inside _track() (self rate-limited to once/24h) — there is
no scheduler for it by design.

Two sinks, and only one of them leaves the process:

  * usage_events — the protected application store. It holds the netid because
    the account-deletion route reaches it, and it is bounded by
    USAGE_EVENTS_RETENTION_DAYS and by that deletion.
  * onesrm_events_total — a Prometheus counter with a CLOSED event vocabulary
    and no account or device identifier in any label. A stable hash on `uid`
    still identified a returning account across scrapes, so a growth chart of
    "how many people" was really a chart of distinct hashes. Per-person counts
    come from the table at render time (app/observability.py), where the entity
    count is one SQL aggregate and nothing per-account is exported.

Imports app.db + app.metrics only; re-exported from app.app.
"""
import logging
import os
import threading
import time

from . import metrics
from .db import insert_usage_event, prune_usage_events

log = logging.getLogger("onesrm")


_usage_prune_lock = threading.Lock()
_usage_prune_last = 0.0


def _usage_retention_days():
    try:
        return max(1, int(os.environ.get("USAGE_EVENTS_RETENTION_DAYS", "365")))
    except ValueError:
        return 365


def _prune_usage_events(now=None):
    """Delete usage_events older than the retention window; at most once per
    day per process (claimed under the lock BEFORE the delete). Returns rows
    deleted, or -1 when the slot was already used this day / the delete failed.
    ponytail: runs on the next _track, so a fully idle process simply prunes
    on its next event — rows only grow when events are written anyway."""
    global _usage_prune_last
    now = time.time() if now is None else now
    with _usage_prune_lock:
        if now - _usage_prune_last < 86400:
            return -1
        _usage_prune_last = now
    days = _usage_retention_days()
    try:
        n = prune_usage_events(int(now) - days * 86400)
    except Exception as e:
        log.info("usage_events prune failed error=%r", e)
        return -1
    # pruned count logged every time the slot runs, so retention is countable
    log.info("usage_events pruned rows=%d retention_days=%d", n, days)
    return n


# The closed event vocabulary. `event` is a Prometheus label value, so an id
# outside this set would mint a series; _track drops it instead (the DB row is
# dropped too — one rule for both sinks, so a test can never see a half-recorded
# event). Every producer lives in this repo, so this list is a review surface,
# not a client-facing contract.
_USAGE_EVENTS = frozenset({
    "page_view", "item_view",
    "login_ok", "login_fail",
    "sync_ok", "sync_fail", "sync_cached",
    "feedback_fill_ok", "feedback_fill_fail",
})


def _track(event, target="", detail="", user=""):
    """One usage-event row: page views, syncs, feature usage. Closed
    vocabulary (usage_events, and _USAGE_EVENTS above), no PII beyond the netid
    the DB column already requires; never passwords, tokens, or portal
    payloads. ponytail: plain INSERT, no batching — a few rows/day at this
    scale.

    Also mirrors the event into the in-process metric registry, so a dashboard
    can chart activity live instead of only querying SQLite. The labels are
    `event` and `target` ONLY: the netid reaches neither. A truncated sha256
    would still be a stable per-account handle that survives every scrape, which
    is what made a "how many users" panel count hashes instead of people.
    """
    if event not in _USAGE_EVENTS:
        return
    try:
        insert_usage_event(time.strftime("%Y-%m-%d"), user, event, target, detail)
        _prune_usage_events()   # at most once a day (no-op otherwise)
    except Exception as e:
        # INFO, not debug: a permanently broken usage_events table (lock
        # errors, missed migration on a restored backup) used to fail forever
        # with zero trace at prod LOG_LEVEL=INFO — the silent-failure class
        # the reliability audit outlawed. Telemetry failing must stay visible;
        # telemetry working stays quiet.
        log.info("usage track failed event=%s error=%r", event, e)
    # Metric mirror runs whatever the DB did: a locked DB must not blind the
    # live charts too. Both label values are closed: `event` by _USAGE_EVENTS,
    # `target` by the callers (a tab or item name from _TAB_NAMES/_ITEM_NAMES,
    # or the panel route name), truncated as the last line of defence.
    try:
        metrics.inc("onesrm_events_total", event=event,
                    target=(target or "none")[:24])
    except Exception:
        pass
