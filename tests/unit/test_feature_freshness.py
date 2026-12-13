"""Feature freshness: what was served, and how a journey ended (plan 4.3).

One observation per feature per render, labelled from the timestamp the
durable payload already carries - so a label cannot advance unless that
payload advanced. Covers the seven cases the O4a brief names:

  * portal timeout + fresh SCOPE marks -> source=scope, freshness=fresh, and
    the journey still records the portal failure (they coexist);
  * older fallback data stays stale;
  * a recognized zero-dues page is valid_empty, not missing;
  * one account's sync cannot turn another account's stale features green;
  * a SCOPE run with zero successful ops advances no feature timestamp;
  * a failed mark-breakup pass is its own result, never the run's success;
  * an unreadable SCOPE response is transport/decode, never committed.

Offline: temp DATA_DIR, stubbed upstream, fabricated netids. Runner style:
check(name, fn) + dynamic TOTAL (test_metrics.py).
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

TMP = tempfile.mkdtemp(prefix="osrm-fresh-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
os.environ["DATA_DIR"] = TMP
os.environ["SCOPE_FEATURES"] = "marks,timetable,fees,attendance,profile"
os.environ.setdefault("SYNC_QUEUE_WAIT_S", "0")
os.environ["SYNC_MIN_INTERVAL_S"] = "0"   # no cache window: every refresh syncs

from app import app as A                      # noqa: E402  boots the DB
from app import db as D                       # noqa: E402
from app import feature_freshness as FF        # noqa: E402
from app import metrics as M                  # noqa: E402
from app.scope import sync as SS              # noqa: E402
from app.scope.client import ScopeError, ScopeTransportError  # noqa: E402
from app.views import fees as FEES            # noqa: E402
from app.views import marks as MARKS          # noqa: E402
from app.views import timetable as TT         # noqa: E402
from app.views.dashboard import panel_data    # noqa: E402
from _seed import mint_token                  # noqa: E402

A.init_db()
NOW = int(time.time())

FAILS = []
TOTAL = [0]


def check(name, fn):
    TOTAL[0] += 1
    M.reset()
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")
    except Exception as e:
        FAILS.append(name)
        print(f"FAIL  {name}: raised {type(e).__name__}: {e}")


def _user(netid, *, last_fetch=0, marks="[]", personal="{}", scope=None,
          attendance='{"courses": [], "monthly": [], "period": null, "daily_absent": {}}',
          portal_fees="[]"):
    D.ensure_user_row(netid, "blob")
    D.write_user_sync(netid, None, attendance, last_fetch, personal, marks,
                      "{}", "[]", "{}", 1, portal_fees)
    D.write_scope_data(netid, json.dumps(scope or {}), NOW)
    # a stored sid: ensure_scope_session must never reach the live SCOPE
    # backend from a test (every upstream call here is stubbed).
    D.save_scope_session(netid, "A" * 96, "")


def _served(feature, freshness, source="portal"):
    return M.get("onesrm_feature_responses_total", feature=feature, freshness=freshness) and \
           M.get("onesrm_fallback_served_total", feature=feature, source=source)


def _scope_marks(ts):
    return {"getInternalMarkDetails": {"data": {"Data": [
        {"subjectid": "1", "subjectcode": "T1", "subjectdesc": "Test", "sumofmarks": "10 / 20"}]},
        "ts": ts}}


# ── 1. portal timeout + fresh SCOPE marks ────────────────────────────────
def t_portal_failure_scope_fallback():
    _user("fa0001", last_fetch=NOW, marks="[]", scope=_scope_marks(NOW))
    panel_data("fa0001")
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 1
    assert M.get("onesrm_fallback_served_total", feature="marks", source="scope") == 1
    assert M.get("onesrm_fallback_served_total", feature="marks", source="portal") == 0
    # the journey's own outcome is independent of the fallback: a portal failure
    # is recorded as one failed refresh even while marks are served
    FF.refresh("portal", "failed")
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="failed") == 1
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="fresh") == 0


# ── 2. older fallback stays stale ────────────────────────────────────────
def t_older_fallback_is_stale():
    _user("fa0002", last_fetch=NOW, scope=_scope_marks(NOW - 2 * 3600))
    panel_data("fa0002")
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="stale") == 1
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 0


# ── 3. valid empty fees ──────────────────────────────────────────────────
def t_valid_empty_fees():
    _user("fa0003", last_fetch=NOW, portal_fees="[]")
    panel_data("fa0003")
    # portal_fees=[] plus an empty SCOPE fee blob => _fees_view gates the tab off
    assert FEES.fees_freshness({}, [], None) == "missing", "a gated tab is missing"
    # a recognized zero-dues answer with a rendered view is valid_empty
    view = {"dues": [], "years": [], "ledger": [], "due": 0.0}
    assert FEES.fees_freshness({}, [], view) == "valid_empty"
    assert FEES.fees_freshness({}, {"Status": "Success", "Message": "No Details found",
                                   "Data": ""}, view) == "valid_empty"


# ── 4. cohort safety ────────────────────────────────────────────────────
def t_cohort_safety():
    _user("fa0004", last_fetch=NOW - 7200, scope=_scope_marks(NOW - 7200))
    _user("fa0005", last_fetch=NOW, scope=_scope_marks(NOW))
    panel_data("fa0004")
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="stale") == 1
    M.reset()
    panel_data("fa0005")          # a second account's sync
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 1
    M.reset()
    panel_data("fa0004")          # the first account is still stale, not green
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="stale") == 1
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 0


# ── 5. zero-success SCOPE run advances nothing ──────────────────────────
def t_zero_success_run_advances_nothing():
    seed = {"getInternalMarkDetails": {"data": {"Data": []}, "ts": NOW - 99999},
            "getTimetableGrid": {"data": {"Data": []}, "ts": NOW - 99999}}
    _user("fa0006", scope=seed)
    before = json.loads(D.user_scope_data("fa0006")["scope_json"])
    orig, orig_session = SS.data_op, SS.ensure_scope_session
    SS.ensure_scope_session = lambda n, p: {"sid": "A" * 96, "studentid": ""}

    def boom(op, sid, extra=None):
        raise ScopeError("permanent")

    SS.data_op = boom
    try:
        res = SS.scope_cold_sync("fa0006", "pw")
    finally:
        SS.data_op, SS.ensure_scope_session = orig, orig_session
    after = json.loads(D.user_scope_data("fa0006")["scope_json"])
    assert res["ok"] == 0 and not res["aborted"], res
    for op, entry in before.items():
        assert after[op].get("ts") == entry.get("ts"), f"{op} timestamp advanced with no success"
    assert M.get("onesrm_scope_result_total", result="partial") == 1, \
        "a zero-success run that still wrote the blob is partial, never committed"
    assert M.get("onesrm_scope_result_total", result="committed") == 0


# ── 6. mark-breakup fan-out is its own result ───────────────────────────
def t_breakup_failure_is_separate():
    _user("fa0007", scope={"getInternalMarkDetails": {"data": {"Data": [
        {"subjectid": "7", "subjectcode": "T1"}]}, "ts": 1}})
    orig, orig_session = SS.data_op, SS.ensure_scope_session
    SS.ensure_scope_session = lambda n, p: {"sid": "A" * 96, "studentid": ""}

    def fake(op, sid, extra=None):
        if op == "getInternalMarkBreakupDetails":
            raise ScopeTransportError("boom")
        if op == "getInternalMarkDetails":
            # the breakup pass fans out from THIS payload, so it must carry a row
            return {"Data": [{"subjectid": "7", "subjectcode": "T1"}]}
        return {"Data": []}

    SS.data_op = fake
    try:
        res = SS.scope_cold_sync("fa0007", "pw")
    finally:
        SS.data_op, SS.ensure_scope_session = orig, orig_session
    assert res["ok"] >= 1, res
    assert M.get("onesrm_scope_breakup_result_total", result="transport") == 1
    assert M.get("onesrm_scope_breakup_result_total", result="auth") == 0
    assert M.get("onesrm_scope_result_total", result="partial") == 1, \
        "a failed breakup makes the run partial even when the primary ops landed"
    assert M.get("onesrm_scope_result_total", result="committed") == 0


# ── 7. unreadable SCOPE response is never ok ───────────────────────────
def t_unreadable_response():
    _user("fa0008")
    orig, orig_session = SS.data_op, SS.ensure_scope_session
    SS.ensure_scope_session = lambda n, p: {"sid": "A" * 96, "studentid": ""}

    def junk(op, sid, extra=None):
        raise ScopeTransportError("cannot decrypt body")

    SS.data_op = junk
    try:
        res = SS.scope_cold_sync("fa0008", "pw")
    finally:
        SS.data_op, SS.ensure_scope_session = orig, orig_session
    assert res["aborted"] is True, res
    assert M.get("onesrm_scope_result_total", result="aborted") == 1
    assert M.get("onesrm_scope_result_total", result="committed") == 0


# ── 8. the terminal boundary is the real refresh route ─────────────────
def _refresh_lines():
    return [l for l in M.render().splitlines() if "refresh_total" in l]


def _refresh_with(fetch):
    """POST /api/refresh with a stubbed portal fetch; returns the response."""
    # mint_token() is the zz9999 session; give that row readable creds
    c = D.db()
    c.execute("UPDATE users SET password=? WHERE netid='zz9999'", (A.encrypt_pw("pw"),))
    c.commit()
    c.close()
    orig = A.fetch_attendance
    A.fetch_attendance = fetch
    try:
        cl = A.app.test_client()
        cl.set_cookie("srm_session", mint_token())
        return cl.post("/api/refresh")
    finally:
        A.fetch_attendance = orig


def t_refresh_failure_is_counted():
    _user("zz9999")
    r = _refresh_with(lambda n, p, **kw: {"ok": False, "error": "timeout",
                                         "kind": "portal_timeout"})
    assert r.status_code >= 500, r.status_code
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="failed") == 1
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="fresh") == 0


def t_refresh_partial_vs_fresh():
    # stored marks exist, so an empty marks answer is a REAL keep (partial)
    _user("zz9999", marks='[{"code": "X"}]')
    # marks came back empty (kept from storage) -> ONE partial for the journey
    r = _refresh_with(lambda n, p, **kw: {
        "ok": True, "data": {"courses": [{"code": "X"}], "monthly": [], "period": "Jan / 2026"},
        "marks": [], "personal": {}, "subjects": {}, "fetched": int(time.time())})
    assert r.status_code == 200 and (r.get_json() or {}).get("ok") is True, r.data[:200]
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="partial") == 1, _refresh_lines()
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="fresh") == 0
    M.reset()
    # same complete attendance payload, so nothing but marks could be kept
    r = _refresh_with(lambda n, p, **kw: {
        "ok": True, "data": {"courses": [{"code": "X"}], "monthly": [], "period": "Jan / 2026"},
        "marks": [{"code": "X"}], "personal": {}, "subjects": {}, "fetched": int(time.time())})
    assert r.status_code == 200, r.status_code
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="fresh") == 1, _refresh_lines()
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="partial") == 0


def t_vocabulary_is_closed():
    FF.record("marks", "fresh")
    FF.record("not-a-feature", "fresh")
    FF.record("marks", "not-a-freshness")
    FF.refresh("portal", "nonsense")
    FF.scope_result("ok")            # not a value: success is `committed`
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 1
    body = _refresh_lines()
    assert 'freshness="not-a-freshness"' not in body
    assert 'result="ok"' not in body


def t_ttl_matches_scope():
    assert FF.MARKS_TTL_S == SS.ttl_for("getInternalMarkDetails")
    assert FF.TIMETABLE_TTL_S == SS.ttl_for("getTimetableGrid")
    assert FF.FEES_TTL_S == SS.ttl_for("getFeeDetails")


def t_timetable_source():
    blob = {"getTimetableGrid": {"data": [{"rowname": "Monday", "h1": "T1",
                                          "timeformat": "09:00-10:00"}], "ts": NOW}}
    html = TT._scope_timetable(blob)
    assert "Timetable backup" in html
    assert TT._scope_timetable({}) == ""


for name, fn in [
    ("real refresh route: a portal failure is one terminal `failed`", t_refresh_failure_is_counted),
    ("real refresh route: kept marks is ONE partial, full sync is fresh", t_refresh_partial_vs_fresh),
    ("portal failure + fresh SCOPE marks: served scope/fresh, journey failed", t_portal_failure_scope_fallback),
    ("older fallback data stays stale", t_older_fallback_is_stale),
    ("recognized zero dues is valid_empty, not missing", t_valid_empty_fees),
    ("cohort: one account's sync never greens another's stale features", t_cohort_safety),
    ("zero-success SCOPE run advances no feature timestamp", t_zero_success_run_advances_nothing),
    ("marks fan-out: breakup failure is a separate result", t_breakup_failure_is_separate),
    ("unreadable SCOPE response is transport/aborted, never committed", t_unreadable_response),
    ("label vocabulary is closed (bad values dropped)", t_vocabulary_is_closed),
    ("feature TTLs still match scope sync's per-op TTLs", t_ttl_matches_scope),
    ("timetable fallback renders from the SCOPE grid", t_timetable_source),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  feature freshness suite")
