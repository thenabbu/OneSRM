"""Terminal login/refresh outcomes: one observation per ACCEPTED attempt.

Plan 4.3 items 1-2. Every check drives the real `/api/login` or `/api/refresh`
route with the portal pipeline stubbed: no network, no portal, fabricated
netids, fixture passwords only.

The defects this pins, all of them silent in metrics before:
  * a login that fetched the portal and then failed to persist answered 500 and
    was still counted as a successful login (no outcome dimension existed);
  * a true credential rejection, a WAF/blocked page and a local busy refusal
    were indistinguishable — the incident that made every account look like a
    wrong password had no counter of its own;
  * a recognized zero-dues fees page and a fees page whose header contract is
    gone both looked "empty";
  * a refresh that served stored marks while refreshing attendance was a plain
    success, and a refresh with no stored credentials was not counted at all.

Run: python tests/unit/test_login_outcomes.py
"""
import json
import logging
import os
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
TMP = tempfile.mkdtemp(prefix="osrm-login-outcomes-")
os.environ["DATA_DIR"] = TMP
os.environ["SCOPE_FEATURES"] = "off"      # never reach the SCOPE backend
os.environ["SYNC_QUEUE_WAIT_S"] = "0"
os.environ["SYNC_MIN_INTERVAL_S"] = "0"   # every refresh here must reach the stub

from _seed import mint_token, seed  # noqa: E402
from app import app as A  # noqa: E402
from app import http_scraper as H  # noqa: E402
from app import metrics as M  # noqa: E402
from app import routes_sync as R  # noqa: E402

PW = "fixture-pw-7f21"
LOGIN_NETID = "zz0o4b"
OUTCOMES = ("ok", "bad_credentials", "upstream_reject", "transport_failure",
            "local_refusal", "unexpected", "unclassified")
REFRESH_OUTCOMES = ("fresh", "cached", "partial", "refused", "failed")

# The shape a real successful fetch returns; empty payloads are what make the
# merge PRESERVE stored data, so this fixture is also the "nothing new" case.
FETCH = {"ok": True, "data": {"courses": [], "monthly": [], "period": None},
         "personal": {}, "photo": "", "courses": [], "marks": [], "subjects": {},
         "fetched": int(time.time())}

FAILS = []
TOTAL = [0]


def check(name, fn):
    TOTAL[0] += 1
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")
    except Exception as e:
        FAILS.append(name)
        print(f"FAIL  {name}: raised {type(e).__name__}: {e}")


def _reset():
    M.reset()
    A._ip_attempts.clear()
    R._sync_flights.clear()


def _op(operation, outcome):
    return M.get("onesrm_operation_total", operation=operation, outcome=outcome)


def _attempts(operation, outcomes):
    """Every terminal observation recorded for one operation."""
    return sum(_op(operation, o) for o in outcomes)


def _boom(exc):
    def _raise(*a, **k):
        raise exc
    return _raise


def _login(payload=None, exc=None, persist=None, token=None, netid=LOGIN_NETID):
    """POST /api/login once with the portal pipeline stubbed."""
    orig = (R.fetch_attendance, R.persist_sync, R.make_session_token)
    R.fetch_attendance = _boom(exc) if exc else (lambda *a, **k: dict(payload))
    if persist is not None:
        R.persist_sync = persist
    if token is not None:
        R.make_session_token = token
    try:
        return A.app.test_client().post(
            "/api/login", json={"netid": netid, "password": PW})
    finally:
        R.fetch_attendance, R.persist_sync, R.make_session_token = orig


def _refresh(payload):
    """POST /api/refresh for the seeded account zz9999 (marks already stored)."""
    seed()
    c = A.db()
    c.execute("UPDATE users SET password=?, marks_json=? WHERE netid='zz9999'",
              (A.encrypt_pw(PW), json.dumps([{"code": "1BAS0001", "name": "Stored"}])))
    c.commit()
    c.close()
    orig = R.fetch_attendance
    R.fetch_attendance = lambda *a, **k: dict(payload)
    cl = A.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    try:
        return cl.post("/api/refresh")
    finally:
        R.fetch_attendance = orig


# ── 1. ok means: fetched, persisted AND session issued ───────────────────
def t_ok_after_commit():
    _reset()
    r = _login(dict(FETCH))
    assert r.status_code == 200, r.data[:200]
    assert _op("login", "ok") == 1, f"one ok expected, got {_op('login', 'ok')}"
    assert M.hist_count("onesrm_operation_duration_seconds",
                        operation="login", outcome="ok") == 1
    assert _attempts("login", OUTCOMES) == 1, "exactly one terminal observation"


def t_commit_failure_is_not_ok():
    _reset()
    r = _login(dict(FETCH), persist=_boom(RuntimeError("simulated commit failure")))
    assert r.status_code == 500, f"a failed commit must 500, got {r.status_code}"
    assert _op("login", "ok") == 0, \
        "a portal fetch followed by a failed commit must add ZERO ok logins"
    assert _op("login", "unexpected") == 1, "the attempt must still be observed once"
    assert _attempts("login", OUTCOMES) == 1


def t_session_failure_is_not_ok():
    _reset()
    r = _login(dict(FETCH), token=_boom(RuntimeError("simulated session failure")))
    assert r.status_code == 500, r.status_code
    assert _op("login", "ok") == 0, "no session issued is not a successful login"
    assert _op("login", "unexpected") == 1
    assert _attempts("login", OUTCOMES) == 1


# ── 2. failure classes stay apart ────────────────────────────────────────
def t_rejection_vs_upstream_reject():
    _reset()
    r = _login(A.sync_error("bad_credentials",
                            "invalid credentials \u2014 check your NetID/password"))
    assert r.status_code == 401, r.status_code
    assert _op("login", "bad_credentials") == 1
    assert _op("login", "upstream_reject") == 0

    # the 2026-11-19 incident shape: the portal (or its WAF) answers, but never
    # judges the password. That is NOT a credentials verdict.
    _reset()
    r = _login(A.sync_error("portal_blocked", "blocked page from the proxy"))
    assert r.status_code == 503, r.status_code
    assert _op("login", "upstream_reject") == 1
    assert _op("login", "bad_credentials") == 0, \
        "a blocked/changed page must never be sold as a credential rejection"
    for kind in ("portal_throttled", "markup_changed"):
        _reset()
        _login(A.sync_error(kind, "upstream said no"))
        assert _op("login", "upstream_reject") == 1, kind
    # the portal never answered at all: an outage, not a refusal we can read
    _reset()
    _login(A.sync_error("portal_down", "portal not responding"))
    assert _op("login", "transport_failure") == 1, \
        "a typed transport failure must not look like a portal-side reject"
    assert _op("login", "upstream_reject") == 0


def t_local_refusal_and_unclassified():
    _reset()
    r = _login(A.sync_error("busy", "Sync in progress. Try again in about a minute."))
    assert r.status_code == 503, r.status_code
    assert _op("login", "local_refusal") == 1
    assert _op("login", "upstream_reject") == 0, "a local refusal never left our code"

    # a failure with no typed kind still gets exactly one bounded observation
    _reset()
    r = _login({"ok": False, "error": "bare stub result"})
    assert r.status_code == 503, r.status_code
    assert _op("login", "unclassified") == 1
    assert _attempts("login", OUTCOMES) == 1


def t_pipeline_crash_is_unexpected():
    _reset()
    r = _login(exc=RuntimeError("simulated pipeline crash"))
    assert r.status_code == 500, r.status_code
    assert _op("login", "unexpected") == 1
    assert _op("login", "ok") == 0
    assert _attempts("login", OUTCOMES) == 1


def t_scope_only_branches():
    """PORTAL_LOGIN=off: 'no stored row' is a local refusal, a wrong password
    against a stored row is a credential verdict."""
    seed()
    c = A.db()
    c.execute("UPDATE users SET password=? WHERE netid='zz9999'",
              (A.encrypt_pw(PW),))
    c.commit()
    c.close()
    os.environ["PORTAL_LOGIN"] = "off"
    try:
        _reset()
        r = A.app.test_client().post("/api/login",
                                     json={"netid": "zznone", "password": PW})
        assert r.status_code == 401, r.status_code
        assert _op("login", "local_refusal") == 1, "nothing to compare against is a refusal"
        assert _op("login", "bad_credentials") == 0

        _reset()
        r = A.app.test_client().post("/api/login",
                                     json={"netid": "zz9999", "password": "wrong-pw"})
        assert r.status_code == 401, r.status_code
        assert _op("login", "bad_credentials") == 1, "a stored password was compared"
        assert _op("login", "local_refusal") == 0
    finally:
        os.environ.pop("PORTAL_LOGIN", None)


# ── 3. portal parse outcomes: valid empty is not a failure ───────────────
def t_parse_outcomes():
    _reset()
    H._record_parse("fees", [], [])
    assert M.get("onesrm_parse_total", source="portal", feature="fees",
                 outcome="valid_empty") == 1, "recognized zero dues is valid_empty"
    H._record_parse("fees", [{"amount_to_pay": "3150"}], [])
    assert M.get("onesrm_parse_total", source="portal", feature="fees",
                 outcome="parsed") == 1
    H._record_parse("fees", None, [])
    assert M.get("onesrm_parse_total", source="portal", feature="fees",
                 outcome="failed") == 1, "a gone header contract is a parser failure"
    body = "<tr><td>reference-canary-body-9f3a</td></tr>"
    H._record_parse("fees", body, [])
    assert M.get("onesrm_parse_total", source="portal", feature="fees",
                 outcome="unclassified") == 1
    rendered = M.render()
    assert "reference-canary-body" not in rendered, \
        "a parser label must never carry page text"
    assert len({ln.split('{')[0].split(' ')[0] for ln in rendered.splitlines()
                if ln.startswith("onesrm_parse_total{")}) == 1, \
        "one family, one bounded vocabulary"


# ── 4. refresh: fresh / cached / partial / refused / failed, one each ────
def _fresh_payload(marks):
    return dict(FETCH, marks=marks)


def t_refresh_fresh_and_partial():
    _reset()
    r = _refresh(_fresh_payload([{"code": "1NEW999", "name": "Fresh"}]))
    assert r.status_code == 200 and "cached" not in r.get_json(), r.data[:200]
    assert _op("refresh", "fresh") == 1, "a complete answer is fresh"
    assert _attempts("refresh", REFRESH_OUTCOMES) == 1

    # stored marks + an empty marks answer: attendance may have refreshed, the
    # marks served are old -> ONE partial for the journey, never two successes
    _reset()
    r = _refresh(_fresh_payload([]))
    assert r.status_code == 200, r.data[:200]
    assert _op("refresh", "partial") == 1, "preserved marks make the journey partial"
    assert _op("refresh", "fresh") == 0
    assert _attempts("refresh", REFRESH_OUTCOMES) == 1


def t_refresh_failed_and_refused():
    _reset()
    r = _refresh(A.sync_error("portal_down", "portal not responding"))
    assert r.status_code == 503, r.status_code
    assert _op("refresh", "failed") == 1
    assert _op("refresh", "refused") == 0
    assert _attempts("refresh", REFRESH_OUTCOMES) == 1

    _reset()
    r = _refresh(A.sync_error("busy", "Sync in progress. Try again in about a minute."))
    assert r.status_code == 503, r.status_code
    assert _op("refresh", "refused") == 1, "a local refusal never reached the portal"
    assert _op("refresh", "failed") == 0

    # refused before any work at all: the account has no stored credential
    _reset()
    c = A.db()
    c.execute("DELETE FROM users WHERE netid='zz9999'")
    c.commit()
    c.close()
    cl = A.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    r = cl.post("/api/refresh")
    assert r.status_code == 401, r.status_code
    assert _op("refresh", "refused") == 1
    assert _attempts("refresh", REFRESH_OUTCOMES) == 1


def t_refresh_cached_carries_cache_age():
    os.environ["SYNC_MIN_INTERVAL_S"] = "300"
    try:
        _reset()
        seed()                      # last_fetch = now -> inside the cache window
        c = A.db()                  # seed's password is a placeholder, not a blob
        c.execute("UPDATE users SET password=? WHERE netid='zz9999'",
                  (A.encrypt_pw(PW),))
        c.commit()
        c.close()
        cl = A.app.test_client()
        cl.set_cookie("srm_session", mint_token())
        r = cl.post("/api/refresh")
        assert r.status_code == 200, r.data[:200]
        assert r.get_json().get("cached") is True, r.data[:200]
        assert _op("refresh", "cached") == 1
        assert _attempts("refresh", REFRESH_OUTCOMES) == 1
        assert M.hist_count("onesrm_refresh_cache_age_seconds") == 1, \
            "the age of the data served must be recorded, separate from the wait"
    finally:
        os.environ["SYNC_MIN_INTERVAL_S"] = "0"


# ── 4b. a joined refresh inherits the runner's ONE outcome ───────────────
def t_refresh_join_inherits_one_outcome():
    _reset()
    seed()
    c = A.db()
    c.execute("UPDATE users SET password=? WHERE netid='zz9999'", (A.encrypt_pw(PW),))
    c.commit()
    c.close()
    # the flight a concurrent refresh of the same account left behind: done,
    # outcome already decided by the runner
    done = threading.Event()
    done.set()
    R._sync_flights["zz9999"] = {"done": done, "res": {"ok": True, "joined": True},
                                 "outcome": "fresh"}
    orig = R.fetch_attendance
    R.fetch_attendance = _boom(AssertionError("a joiner must never fetch the portal"))
    cl = A.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    try:
        r = cl.post("/api/refresh")
    finally:
        R.fetch_attendance = orig
        R._sync_flights.clear()
    assert r.status_code == 200, r.data[:200]
    assert r.get_json().get("joined") is True, r.data[:200]
    assert _op("refresh", "fresh") == 1, "the joiner inherits the runner's outcome"
    assert _attempts("refresh", REFRESH_OUTCOMES) == 1, "one request, one observation"
    assert M.hist_count("onesrm_refresh_lock_wait_seconds") == 1, \
        "the wait for somebody else's sync is its own observation"
    assert M.hist_count("onesrm_operation_duration_seconds",
                        operation="refresh", outcome="fresh") == 1, \
        "the joiner's own wait is a work duration, not a second outcome"


# ── 4c. a refresh that CRASHED is still one terminal answer ───────────────
def t_refresh_crash_is_one_failed():
    """The mirror of the login 500 hole: `fetch_attendance` raising used to
    leave the refresh with NO observation at all, so a crashing pipeline looked
    like traffic that never happened."""
    _reset()
    seed()
    c = A.db()
    c.execute("UPDATE users SET password=? WHERE netid='zz9999'", (A.encrypt_pw(PW),))
    c.commit()
    c.close()
    orig = R.fetch_attendance
    R.fetch_attendance = _boom(RuntimeError("simulated pipeline crash"))
    cl = A.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    try:
        r = cl.post("/api/refresh")
    finally:
        R.fetch_attendance = orig
    assert r.status_code == 500, r.status_code
    assert _op("refresh", "failed") == 1, "a crashed refresh must still be observed once"
    assert _attempts("refresh", REFRESH_OUTCOMES) == 1, "exactly one terminal observation"
    assert _op("refresh", "fresh") == 0
    assert _op("refresh", "refused") == 0, "a crash is not a local refusal"


# ── 5. no credential or portal text in what the app logs ────────────────
def t_no_credential_or_body_in_logs():
    records = []

    class Cap(logging.Handler):
        def emit(self, record):
            records.append(record)

    cap = Cap(level=logging.DEBUG)
    root = logging.getLogger()
    root.addHandler(cap)
    try:
        for payload, exc, persist in (
                (dict(FETCH), None, None),
                (dict(FETCH), None, _boom(RuntimeError("simulated commit failure"))),
                (A.sync_error("bad_credentials", "invalid credentials"), None, None),
                (A.sync_error("portal_blocked", "blocked page"), None, None),
                (dict(FETCH), RuntimeError("simulated pipeline crash"), None)):
            _reset()
            _login(payload, exc=exc, persist=persist)
        rendered = M.render()
    finally:
        root.removeHandler(cap)
    text = "\n".join(r.getMessage() for r in records)
    assert text, "the app logged nothing at all — the capture is broken"
    assert PW not in text, "the fixture password reached a log line"
    assert PW not in rendered, "the fixture password reached the metrics exposition"
    assert "reference-canary-body" not in text, "page text reached a log line"


for name, fn in [
    ("ok login observed once, after the commit", t_ok_after_commit),
    ("post-fetch commit failure: 500, zero ok, one observation", t_commit_failure_is_not_ok),
    ("session failure after the commit: zero ok, one observation", t_session_failure_is_not_ok),
    ("credential rejection vs portal-side reject are distinguishable", t_rejection_vs_upstream_reject),
    ("local refusal and unclassified fallback", t_local_refusal_and_unclassified),
    ("pipeline crash is unexpected, never ok", t_pipeline_crash_is_unexpected),
    ("SCOPE-only: no stored row refuses, wrong password is bad_credentials", t_scope_only_branches),
    ("fees parse: valid_empty / parsed / failed / unclassified", t_parse_outcomes),
    ("refresh fresh vs partial, one observation each", t_refresh_fresh_and_partial),
    ("refresh failed vs refused, one observation each", t_refresh_failed_and_refused),
    ("refresh cached records cache age separately", t_refresh_cached_carries_cache_age),
    ("refresh join inherits one outcome, one lock wait", t_refresh_join_inherits_one_outcome),
    ("refresh crash: 500 and exactly one failed observation", t_refresh_crash_is_one_failed),
    ("no credential or portal body in logs or exposition", t_no_credential_or_body_in_logs),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  login outcome suite")
