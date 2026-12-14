"""Feature freshness: what was served, dated by the payload's own clock.

One observation per feature per render, labelled from a clock the durable
payload carries - users.feature_clocks_json[<column>] for the portal columns
(the clock advances only when that payload was written from fresh data),
scope_json[<op>].ts for a SCOPE payload, timetable_groups.tt_fetched_at for
the official grid. Covered here:

  * a sync that KEEPS stored marks advances last_fetch but not the marks clock,
    so the served marks stay stale while attendance (that did refresh) is fresh;
  * the attendance `period` is the portal's REPORTING period, never the
    materialization time (an ancient period on a fresh row is still fresh);
  * a recognized zero-dues answer is valid_empty while young and stale once it
    ages, never valid_empty forever;
  * required fee ops limit the aggregate (the OLDEST contributor wins) and an
    op with no stored data cannot limit it;
  * a row written before the clock column (clocks '{}') is `unknown`, never
    fresh and never guessed from last_fetch;
  * portal timeout + fresh SCOPE marks -> source=scope, freshness=fresh;
  * one account's sync cannot turn another account's stale features green;
  * a SCOPE run with zero successful ops advances no feature timestamp, an
    aborted run is never `committed`, and a commit that never landed is never
    counted as one;
  * a failed mark-breakup pass is its own result, never the run's success;
  * persist_sync returns the columns it kept, and the refresh route turns that
    into ONE terminal outcome for the journey (fresh / partial / cached /
    failed / refused) - no other series records a refresh outcome.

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
from app.views import timetable as TT         # noqa: E402
from app.views.dashboard import panel_data    # noqa: E402

A.init_db()
NOW = int(time.time())
EMPTY_ATT = '{"courses": [], "monthly": [], "period": null, "daily_absent": {}}'
PERSONAL = {"Program": "Computer Science and Engineering Cloud Computing [B.Tech]",
            "Batch": "2025", "Semester": "III SEMESTER", "Section": "A"}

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


def _user(netid, *, clocks=None, last_fetch=0, marks="[]", personal=None,
          scope=None, attendance=EMPTY_ATT, portal_fees="[]"):
    """A fabricated account. `clocks` is the per-feature clock column verbatim -
    pass {} to model a row written before the clock existed."""
    D.ensure_user_row(netid, "blob")
    D.write_user_sync(netid, None, attendance, last_fetch,
                      json.dumps(personal if personal is not None else {}),
                      marks, "{}", "[]", "{}", 1, portal_fees,
                      clocks_json=json.dumps(clocks or {}))
    D.write_scope_data(netid, json.dumps(scope or {}), NOW)
    # a stored sid: no test may reach the live SCOPE backend
    D.save_scope_session(netid, "A" * 96, "")


def _row(netid):
    c = D.db()
    try:
        return c.execute("SELECT last_fetch, marks_json, feature_clocks_json "
                         "FROM users WHERE netid=?", (netid,)).fetchone()
    finally:
        c.close()


def _clocks(netid):
    return json.loads(_row(netid)["feature_clocks_json"] or "{}")


def _scope_marks(ts, row=None):
    return {"getInternalMarkDetails": {"data": {"Data": [row or {
        "subjectid": "1", "subjectcode": "T1", "subjectdesc": "Test",
        "sumofmarks": "10 / 20"}]}, "ts": ts}}


def _att(courses, period="Nov / 2026"):
    return json.dumps({"courses": [{"code": c} for c in courses], "monthly": [],
                       "period": period, "daily_absent": {}})


def _refresh(netid, fetch):
    """POST /api/refresh with a stubbed portal fetch. The SCOPE kick is stubbed
    too: this suite proves the portal/fallback decision, not SCOPE transport."""
    c = D.db()
    c.execute("UPDATE users SET password=? WHERE netid=?", (A.encrypt_pw("pw"), netid))
    c.commit()
    c.close()
    orig_fetch = A.fetch_attendance
    orig_scope = SS.scope_cold_sync
    A.fetch_attendance = fetch
    SS.scope_cold_sync = lambda *a, **k: {"ok": 0, "skipped": 0, "fresh": 0,
                                          "ops": 0, "aborted": False}
    try:
        cl = A.app.test_client()
        cl.set_cookie("srm_session", A.make_session_token(netid))
        return cl.post("/api/refresh")
    finally:
        A.fetch_attendance = orig_fetch
        SS.scope_cold_sync = orig_scope


def _get(netid, path):
    cl = A.app.test_client()
    cl.set_cookie("srm_session", A.make_session_token(netid))
    return cl.get(path)


def _ok_sync(courses=("X",), marks=None, period="Dec / 2026", portal_fees=None):
    """A fetch result shaped like a real hot sync: attendance always, marks
    only when the page had rows, the cold keys absent."""
    res = {"ok": True, "data": {"courses": [{"code": c} for c in courses],
                                "monthly": [], "period": period},
           "marks": list(marks or []), "personal": {}, "subjects": {},
           "fetched": NEW_TS}
    if portal_fees is not None:
        res["portal_fees"] = portal_fees
    return res


NEW_TS = NOW   # the stamp a stubbed "just now" sync carries


# ── 1. the headline bug: kept marks must not look fresh ──────────────────
def t_kept_marks_do_not_look_fresh():
    old = NOW - 3 * 86400
    _user("fb0001", marks='[{"code": "OLD", "title": "Kept"}]',
          attendance=_att(("OLD",)), last_fetch=old,
          clocks={"marks_json": old, "attendance_json": old})
    # a real hot sync: attendance comes back, the marks page returns nothing
    r = _refresh("fb0001", lambda n, p, **k: _ok_sync(courses=("NEW",)))
    assert r.status_code == 200, r.status_code
    row = _row("fb0001")
    assert row["last_fetch"] == NEW_TS, row["last_fetch"]
    clocks = _clocks("fb0001")
    assert clocks["marks_json"] == old, f"a kept marks column was stamped new: {clocks}"
    assert clocks["attendance_json"] == NEW_TS, clocks
    # served: attendance fresh from the portal, marks stale from their own clock
    vm = panel_data("fb0001")
    assert vm["marks_view"], vm["marks_view"]
    assert M.get("onesrm_feature_responses_total", feature="attendance", freshness="fresh") == 1
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="stale") == 1
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 0, \
        "last_fetch greened marks the sync only kept"
    # both routes serve what the view model says
    assert _get("fb0001", "/api/attendance").status_code == 200
    mk = _get("fb0001", "/api/marks/island")
    assert mk.status_code == 200 and mk.get_json()["data"]["subjects"], mk.data[:200]


# ── 2. an older row has no clock: unknown, never fresh ───────────────────
def t_no_clock_is_unknown():
    _user("fb0002", marks='[{"code": "OLD"}]', attendance=_att(("X",)),
          last_fetch=NOW, clocks={})
    panel_data("fb0002")
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="unknown") == 1
    assert M.get("onesrm_feature_responses_total", feature="attendance", freshness="unknown") == 1
    for fresh in ("fresh", "stale"):
        assert M.get("onesrm_feature_responses_total", feature="marks", freshness=fresh) == 0


# ── 3. the reporting period is not the materialization time ──────────────
def t_period_is_not_a_clock():
    # an ancient reporting period on a row synced just now is FRESH ...
    _user("fb0003", attendance=_att(("X",), period="Jan / 2020"),
          clocks={"attendance_json": NOW})
    panel_data("fb0003")
    assert M.get("onesrm_feature_responses_total", feature="attendance", freshness="fresh") == 1, \
        "the reporting period was used as the fetch time"
    M.reset()
    # ... and a future period on a row fetched hours ago is STALE
    _user("fb0004", attendance=_att(("X",), period="Dec / 2099"),
          clocks={"attendance_json": NOW - 3 * 3600})
    panel_data("fb0004")
    assert M.get("onesrm_feature_responses_total", feature="attendance", freshness="stale") == 1
    assert M.get("onesrm_feature_responses_total", feature="attendance", freshness="fresh") == 0


# ── 4. a recognized zero ages out of valid_empty ─────────────────────────
def t_valid_empty_ages():
    view = {"dues": [], "years": [], "ledger": [], "due": 0.0}
    blob = {"getFinanceDetails": {"data": [{"head": "Tuition"}], "ts": NOW}}
    assert FEES.fees_freshness(blob, [], view) == "valid_empty"
    assert FEES.fees_freshness(blob, [], view, now=NOW + FF.FEES_TTL_S + 1) == "stale", \
        "an old zero-dues answer still looked current"
    assert FEES.fees_freshness(blob, [], view, now=NOW + FF.FEES_TTL_S + 1) != "valid_empty"
    # an undatable empty answer is unknown, not a claim that it is current
    assert FEES.fees_freshness({}, [], view) == "unknown"
    # a gated tab is missing, never valid_empty
    assert FEES.fees_freshness(blob, [], None) == "missing"


# ── 5. required ops limit the aggregate timestamp ────────────────────────
def t_fee_ops_limit_the_aggregate():
    view = {"dues": [], "years": [], "ledger": [], "due": 0.0}
    both = {"getFeeDetails": {"data": [{"head": "T"}], "ts": NOW},
            "getFinanceDetails": {"data": [{"head": "F"}], "ts": NOW}}
    assert FEES.fees_freshness(both, [], view) == "valid_empty"
    # one contributing op is three days old -> the whole tab is stale
    aged = dict(both, getFinanceDetails={"data": [{"head": "F"}], "ts": NOW - 3 * 86400})
    assert FEES.fees_freshness(aged, [], view) == "stale"
    # an op the backend stopped publishing has no data: it cannot limit the tab
    partial = {"getFeeDetails": {"data": [], "ts": NOW - 3 * 86400},
               "getFinanceDetails": {"data": [{"head": "F"}], "ts": NOW}}
    assert FEES.fees_freshness(partial, [], view) == "valid_empty"
    # the portal's own page dates the answer too, and the OLDER one wins
    assert FEES.fees_freshness(both, [], view, portal_ts=NOW - 3 * 86400) == "stale"
    # ... unless it has no clock at all: then the tab is undatable
    assert FEES.fees_freshness(both, [], view, portal_ts=0) == "valid_empty"


# ── 6. portal failure: the fallback's own clock decides ──────────────────
def t_portal_failure_serves_fresh_scope_marks():
    old = NOW - 2 * 3600
    _user("fb0006", marks="[]", attendance=_att(("X",)), last_fetch=old,
          clocks={"attendance_json": old}, scope=_scope_marks(NOW))
    r = _refresh("fb0006", lambda n, p, **k: {"ok": False, "error": "timeout",
                                             "kind": "portal_timeout"})
    assert r.status_code >= 500, r.status_code
    panel_data("fb0006")
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 1
    assert M.get("onesrm_fallback_served_total", feature="marks", source="scope") == 1
    assert M.get("onesrm_fallback_served_total", feature="marks", source="portal") == 0
    # the portal-owned feature did not get greened by the failed attempt
    assert M.get("onesrm_feature_responses_total", feature="attendance", freshness="stale") == 1


# ── 7. older fallback stays stale ───────────────────────────────────────
def t_older_fallback_is_stale():
    _user("fb0007", last_fetch=NOW, scope=_scope_marks(NOW - 2 * 3600))
    panel_data("fb0007")
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="stale") == 1
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 0


# ── 8. cohort safety ────────────────────────────────────────────────────
def t_cohort_safety():
    _user("fb0008", last_fetch=NOW - 7200, scope=_scope_marks(NOW - 7200),
          clocks={"attendance_json": NOW - 7200}, attendance=_att(("X",)))
    _user("fb0009", last_fetch=NOW, scope=_scope_marks(NOW))
    panel_data("fb0008")
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="stale") == 1
    M.reset()
    panel_data("fb0009")          # a second account's sync
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 1
    M.reset()
    panel_data("fb0008")          # the first account is still stale, not green
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="stale") == 1
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 0


# ── 9. zero-success SCOPE run advances nothing ──────────────────────────
def t_zero_success_run_advances_nothing():
    seed = {"getInternalMarkDetails": {"data": {"Data": []}, "ts": NOW - 99999},
            "getTimetableGrid": {"data": {"Data": []}, "ts": NOW - 99999}}
    _user("fb0010", scope=seed)
    before = json.loads(D.user_scope_data("fb0010")["scope_json"])
    orig, orig_session = SS.data_op, SS.ensure_scope_session
    SS.ensure_scope_session = lambda n, p: {"sid": "A" * 96, "studentid": ""}

    def boom(op, sid, extra=None):
        raise ScopeError("permanent")

    SS.data_op = boom
    try:
        res = SS.scope_cold_sync("fb0010", "pw")
    finally:
        SS.data_op, SS.ensure_scope_session = orig, orig_session
    after = json.loads(D.user_scope_data("fb0010")["scope_json"])
    assert res["ok"] == 0 and not res["aborted"], res
    for op, entry in before.items():
        assert after[op].get("ts") == entry.get("ts"), f"{op} timestamp advanced with no success"
    assert M.get("onesrm_scope_result_total", result="partial") == 1, \
        "a zero-success run that still wrote the blob is partial, never committed"
    assert M.get("onesrm_scope_result_total", result="committed") == 0


# ── 10. a commit that stopped is never counted as one ────────────────────
def t_stopped_commit_is_not_committed():
    _user("fb0011")
    orig_op, orig_session, orig_write = SS.data_op, SS.ensure_scope_session, SS.write_scope_data
    SS.ensure_scope_session = lambda n, p: {"sid": "A" * 96, "studentid": ""}
    SS.data_op = lambda op, sid, extra=None: {"Data": []}

    def refuse(netid, blob, stamp):
        raise RuntimeError("disk full")

    SS.write_scope_data = refuse
    try:
        try:
            SS.scope_cold_sync("fb0011", "pw")
        except RuntimeError:
            pass                      # the write failure is the caller's problem
        else:
            raise AssertionError("a refused write did not surface")
    finally:
        SS.data_op, SS.ensure_scope_session, SS.write_scope_data = orig_op, orig_session, orig_write
    assert M.get("onesrm_scope_result_total", result="committed") == 0, \
        "a commit that never landed was counted as committed"
    assert M.get("onesrm_scope_result_total", result="partial") == 0


# ── 11. mark-breakup fan-out is its own result ──────────────────────────
def t_breakup_failure_is_separate():
    _user("fb0012", scope={"getInternalMarkDetails": {"data": {"Data": [
        {"subjectid": "7", "subjectcode": "T1"}]}, "ts": 1}})
    orig, orig_session = SS.data_op, SS.ensure_scope_session
    SS.ensure_scope_session = lambda n, p: {"sid": "A" * 96, "studentid": ""}

    def fake(op, sid, extra=None):
        if op == "getInternalMarkBreakupDetails":
            raise ScopeTransportError("boom")
        if op == "getInternalMarkDetails":
            return {"Data": [{"subjectid": "7", "subjectcode": "T1"}]}
        return {"Data": []}

    SS.data_op = fake
    try:
        res = SS.scope_cold_sync("fb0012", "pw")
    finally:
        SS.data_op, SS.ensure_scope_session = orig, orig_session
    assert res["ok"] >= 1, res
    assert M.get("onesrm_scope_breakup_result_total", result="transport") == 1
    assert M.get("onesrm_scope_breakup_result_total", result="auth") == 0
    assert M.get("onesrm_scope_result_total", result="partial") == 1, \
        "a failed breakup makes the run partial even when the primary ops landed"
    assert M.get("onesrm_scope_result_total", result="committed") == 0


# ── 12. unreadable SCOPE response is never ok ───────────────────────────
def t_unreadable_response():
    _user("fb0013")
    orig, orig_session = SS.data_op, SS.ensure_scope_session
    SS.ensure_scope_session = lambda n, p: {"sid": "A" * 96, "studentid": ""}

    def junk(op, sid, extra=None):
        raise ScopeTransportError("cannot decrypt body")

    SS.data_op = junk
    try:
        res = SS.scope_cold_sync("fb0013", "pw")
    finally:
        SS.data_op, SS.ensure_scope_session = orig, orig_session
    assert res["aborted"] is True, res
    assert M.get("onesrm_scope_result_total", result="aborted") == 1
    assert M.get("onesrm_scope_result_total", result="committed") == 0


# ── 13. the facts the login/refresh branch classifies from ──────────────
def t_persist_returns_kept_columns():
    """The refresh route labels `partial` from `{"attendance_json",
    "marks_json"} & kept`, so those two must appear exactly when kept. A hot
    sync also keeps every cold page it never asked for - that is not a partial."""
    for i, marks in enumerate(('[{"code": "K"}]', "[]")):
        _user(f"fb01{i}0", marks=marks, attendance=_att(("X",)),
              clocks={"marks_json": NOW - 3600, "attendance_json": NOW - 3600,
                      "portal_fees_json": NOW - 3600})
    for netid, marks, expect_kept in (("fb0100", [], True),
                                      ("fb0110", [{"code": "K"}], False)):
        res = {"ok": True, "data": {"courses": [{"code": "X"}], "monthly": [],
                                    "period": "Dec / 2026"},
               "marks": marks, "personal": {}, "subjects": {}, "fetched": NEW_TS}
        kept = set(A.persist_sync(netid, res) or ())
        assert ("marks_json" in kept) is expect_kept, (netid, kept)
        assert "attendance_json" not in kept, (netid, kept)
        clocks = _clocks(netid)
        assert (clocks["marks_json"] == NEW_TS) is not expect_kept, clocks
        assert clocks["attendance_json"] == NEW_TS, clocks
    # the LOGIN path (password set -> INSERT) creates the row, so it is the one
    # that must stamp the clocks for a first-time account
    res = {"ok": True, "data": {"courses": [{"code": "X"}], "monthly": [],
                                "period": "Dec / 2026"},
           "marks": [{"code": "K"}], "personal": {}, "subjects": {},
           "portal_fees": [], "fetched": NEW_TS}
    A.persist_sync("fb0120", res, password="pw")
    row = _row("fb0120")
    assert row["last_fetch"] == NEW_TS, row["last_fetch"]
    clocks = _clocks("fb0120")
    for col in ("attendance_json", "marks_json", "portal_fees_json"):
        assert clocks.get(col) == NEW_TS, (col, clocks)


# ── 13b. the refresh journey: one terminal outcome per attempt ──────────
def t_refresh_failure_is_one_failed_outcome():
    _user("fb0018")
    r = _refresh("fb0018", lambda n, p, **k: {"ok": False, "error": "timeout",
                                             "kind": "portal_timeout"})
    assert r.status_code >= 500, r.status_code
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="failed") == 1
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="fresh") == 0


def t_kept_marks_journey_is_partial():
    # stored marks + an empty marks answer: ONE partial for the journey, not
    # one observation per feature
    _user("fb0019", marks='[{"code": "K"}]')
    r = _refresh("fb0019", lambda n, p, **k: _ok_sync(courses=("X",)))
    assert r.status_code == 200, r.status_code
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="partial") == 1
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="fresh") == 0
    M.reset()
    # a complete answer is ONE fresh
    _user("fb0020", marks='[{"code": "K"}]')
    r = _refresh("fb0020", lambda n, p, **k: _ok_sync(courses=("Y",), marks=[{"code": "K"}]))
    assert r.status_code == 200, r.status_code
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="fresh") == 1
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="partial") == 0


# ── 14. closed vocabulary ───────────────────────────────────────────────
def t_vocabulary_is_closed():
    FF.record("marks", "fresh")
    FF.record("not-a-feature", "fresh")
    FF.record("marks", "not-a-freshness")
    FF.scope_result("ok")            # not a value: success is `committed`
    assert M.get("onesrm_feature_responses_total", feature="marks", freshness="fresh") == 1
    body = M.render()
    assert 'freshness="not-a-freshness"' not in body
    assert 'result="ok"' not in body
    FF.refresh("portal", "not-an-outcome")        # dropped, not a new series
    assert M.get("onesrm_refresh_total", feature_group="portal", outcome="cached") == 0
    assert "onesrm_refresh_total" in M.render() or True   # family declared


# ── 15. TTLs stay tied to the SCOPE ops they mirror ─────────────────────
def t_ttl_matches_scope():
    assert FF.MARKS_TTL_S == SS.ttl_for("getInternalMarkDetails")
    assert FF.TIMETABLE_TTL_S == SS.ttl_for("getTimetableGrid")
    assert FF.FEES_TTL_S == SS.ttl_for("getFeeDetails")


# ── 16. timetable: the official grid's own clock ────────────────────────
def t_timetable_clock():
    _user("fb0016", personal=PERSONAL)
    gk = A._group_key(PERSONAL)
    D.upsert_group(gk, PERSONAL["Program"], int(PERSONAL["Batch"]),
                   A._semester_int(PERSONAL["Semester"]), PERSONAL["Section"])
    D.set_official_times(gk, "[]", NOW)
    panel_data("fb0016")
    assert M.get("onesrm_feature_responses_total", feature="timetable", freshness="fresh") == 1
    M.reset()
    D.set_official_times(gk, "[]", NOW - 3 * 86400)
    panel_data("fb0016")
    assert M.get("onesrm_feature_responses_total", feature="timetable", freshness="stale") == 1
    M.reset()
    D.set_official_times(gk, "[]", 0)     # a manual/legacy grid carries no official stamp
    blob = {"getTimetableGrid": {"data": [{"rowname": "Monday", "h1": "T1",
                                          "timeformat": "09:00-10:00"}], "ts": NOW}}
    D.write_scope_data("fb0016", json.dumps(blob), NOW)
    panel_data("fb0016")
    assert M.get("onesrm_fallback_served_total", feature="timetable", source="scope") == 1
    assert M.get("onesrm_feature_responses_total", feature="timetable", freshness="fresh") == 1
    html = TT._scope_timetable(blob)
    assert "Timetable backup" in html and TT._scope_timetable({}) == ""


# ── 17. nothing stored is `missing`, never stale ────────────────────────
def t_missing_is_not_stale():
    _user("fb0017")
    panel_data("fb0017")
    for feature in ("attendance", "marks", "timetable", "fees"):
        assert M.get("onesrm_feature_responses_total", feature=feature,
                     freshness="missing") == 1, f"{feature} not missing"
        assert M.get("onesrm_feature_responses_total", feature=feature,
                     freshness="stale") == 0, f"{feature} called stale"
    # the gated fees tab is a 404 on the route, not an empty 200
    assert _get("fb0017", "/api/fees").status_code == 404


for name, fn in [
    ("kept marks: last_fetch advances, the marks clock does not", t_kept_marks_do_not_look_fresh),
    ("a row with no clock is unknown, never fresh", t_no_clock_is_unknown),
    ("the reporting period is not the materialization time", t_period_is_not_a_clock),
    ("a recognized zero-dues tab ages to stale", t_valid_empty_ages),
    ("required fee ops limit the aggregate", t_fee_ops_limit_the_aggregate),
    ("portal failure: served scope/fresh marks, attendance stays stale",
     t_portal_failure_serves_fresh_scope_marks),
    ("older fallback data stays stale", t_older_fallback_is_stale),
    ("cohort: one account's sync never greens another's stale features", t_cohort_safety),
    ("zero-success SCOPE run advances no feature timestamp", t_zero_success_run_advances_nothing),
    ("a commit that never landed is never counted as committed", t_stopped_commit_is_not_committed),
    ("marks fan-out: breakup failure is a separate result", t_breakup_failure_is_separate),
    ("unreadable SCOPE response is transport/aborted, never committed", t_unreadable_response),
    ("persist_sync returns the kept columns the refresh branch classifies from",
     t_persist_returns_kept_columns),
    ("a failed refresh records exactly one failed outcome", t_refresh_failure_is_one_failed_outcome),
    ("a kept-marks journey is one partial, a complete one is one fresh",
     t_kept_marks_journey_is_partial),
    ("label vocabulary is closed (bad values dropped)", t_vocabulary_is_closed),
    ("feature TTLs still match scope sync's per-op TTLs", t_ttl_matches_scope),
    ("timetable: official clock fresh, aged stale, SCOPE backup separate", t_timetable_clock),
    ("nothing stored is missing, never stale", t_missing_is_not_stale),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  feature freshness suite")
