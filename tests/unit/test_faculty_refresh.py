"""Faculty refresh: the roster, the matching, the backoff, the URL resolution.

Run: PYTHONPATH=. DATA_DIR=$(mktemp -d) python tests/unit/test_faculty_refresh.py
Standalone like test_healthz.py; no network — fetch is replaced, never called.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time

_TMP = tempfile.mkdtemp(prefix="fac-refresh-")
os.environ["DATA_DIR"] = _TMP
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from app import metrics  # noqa: E402
from app.faculty import contract, fetch, merge, refresh, search, store  # noqa: E402
from app.migrations import migrate_db  # noqa: E402
from app.views import faculty as views_faculty  # noqa: E402
from app.views.faculty import _your_teachers  # noqa: E402

TOTAL, FAILS = 0, 0


def check(name, fn):
    global TOTAL, FAILS
    TOTAL += 1
    try:
        fn()
        print(f"  ok  {name}")
    except Exception as e:
        FAILS += 1
        print(f"  FAIL  {name}: {type(e).__name__}: {e}")


import contextlib  # noqa: E402
import logging  # noqa: E402
import sqlite3  # noqa: E402


class _Captured(logging.Handler):
    """Collect what telemetry said, so a test can assert what it must not say."""

    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())

_CONN = sqlite3.connect(os.path.join(_TMP, "srm.db"), isolation_level=None,
                        check_same_thread=False)
_CONN.row_factory = sqlite3.Row
migrate_db(_CONN)


@contextlib.contextmanager
def _tx():
    """Autocommit connection, explicit transactions: nothing stays open between tests."""
    _CONN.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        _CONN.execute("ROLLBACK")
        raise
    _CONN.execute("COMMIT")


refresh.db = lambda: _CONN            # the module opens db()/transaction() directly
refresh.transaction = _tx


def conn():
    return _CONN


_TABLES = ("faculty", "faculty_field_history", "faculty_rooms", "faculty_taught",
           "faculty_meta", "users")


def fresh():
    for t in _TABLES:
        _CONN.execute(f"DELETE FROM {t}")


def insert(name, dept="cse", phone="", present=1, eid=None):
    _CONN.execute(
        "INSERT INTO faculty (name, name_norm, department_code, phone, employee_id,"
        " srmup_present, first_seen, last_seen) VALUES (?,?,?,?,?,?,0,0)",
        (name, contract.name_norm(name), dept, phone, eid, present))


def set_map(netid, pairs):
    """pairs: [(subject, [(sid, 'Name-Mode')])]"""
    _CONN.execute("INSERT INTO users(netid,password) VALUES(?, 'x')"
                  " ON CONFLICT(netid) DO NOTHING", (netid,))
    _CONN.execute("UPDATE users SET faculty_map_json=? WHERE netid=?",
                  (json.dumps({s: {"staff": st} for s, st in pairs}), netid))


# ---- extraction -----------------------------------------------------------
def t_staff_names():
    fm = {
        "A": {"staff": [["1", "Dr.Priyanka  Gupta-Theory"], ["2", "Kumar  Harsh-Practical"]]},
        "B": {"staff": [["0", "Unknown-Theory"]]},              # harvester placeholder
        "C": {"staff": []},
        "D": {"staff": [["3", "  Amit   Garg -Theory"]]},
    }
    got = contract.staff_names(fm)
    assert got == ["Dr.Priyanka Gupta", "Kumar Harsh", "Amit Garg"], got


def t_staff_names_all_zero_subject_skipped():
    assert contract.staff_names({"X": {"staff": [["0", "Unknown-Theory"]]}}) == []


# ---- matching ------------------------------------------------------------
def t_best_accepts_missing_middle_name():
    fresh()
    insert("Dr. Ashutosh Maurya")
    assert search.best(search.refresh(conn()), "Dr.Ashutosh Kumar Maurya") is not None


def t_best_refuses_shared_first_name():
    fresh()
    insert("Dr. Amit Kukker")
    assert search.best(search.refresh(conn()), "Amit Garg") is None


def t_best_accepts_titled_name():
    fresh()
    insert("Mr. Kumar Harsh", dept="mca")
    hit = search.best(search.refresh(conn()), "Kumar Harsh")
    assert hit and hit["name"] == "Mr. Kumar Harsh", hit


# ---- the roster ----------------------------------------------------------
def t_roster_adds_only_unknown_people():
    fresh()
    insert("Dr. Ashutosh Maurya")
    insert("Mr. Kumar Harsh", dept="mca")
    set_map("zz1111", [("S1", [["1", "Dr. Ashutosh Kumar Maurya-Theory"],
                               ["2", "Kumar Harsh-Theory"],
                               ["3", "Pushpendra Kumar Dwivedi-Theory"]])])
    res = refresh.ensure_feedback_roster()
    total = store.stats(_CONN)["total"]
    assert res["added"] == 1, res                 # only the missing person
    assert total == 3, total


def t_roster_is_idempotent():
    fresh()
    set_map("zz2222", [("S1", [["1", "Nobody Here-Theory"]])])
    first = refresh.ensure_feedback_roster()["added"]
    second = refresh.ensure_feedback_roster()["added"]
    assert (first, second) == (1, 0), (first, second)


def t_roster_stub_is_absent_and_nameless_dept():
    fresh()
    set_map("zz3333", [("S1", [["9", "Stub Only-Theory"]])])
    refresh.ensure_feedback_roster()
    r = _CONN.execute("SELECT * FROM faculty WHERE name_norm='stub only'").fetchone()
    assert r["srmup_present"] == 0 and r["department_code"] == "" and r["phone"] == ""


def t_your_teachers_shows_every_named_teacher():
    fresh()
    insert("Dr. Priyanka Gupta", dept="cse", phone="9355062810")
    insert("Mr. Kumar Harsh", dept="mca")
    pairs = [("S1", [["1", "Dr.Priyanka  Gupta-Theory"], ["2", "Kumar  Harsh-Theory"],
                     ["3", "Someone Gone-Theory"]])]
    set_map("zz4444", pairs)
    fm = {s: {"staff": st} for s, st in pairs}
    refresh.ensure_feedback_roster()
    out = _your_teachers(_CONN, search.refresh(_CONN), store.labels(_CONN), fm)
    assert len(out) == 3, [t["name"] for t in out]


# ---- the sweep -----------------------------------------------------------
def t_truncated_payload_changes_nothing():
    fresh()
    insert("Real Person")
    real = fetch.fetch_list
    fetch.fetch_list = lambda: [{"name": f"x{i}", "employee_id": str(i)} for i in range(3)]
    try:
        res = refresh.refresh_list()
        present = store.stats(_CONN)["present"]
    finally:
        fetch.fetch_list = real
    assert res.get("skipped") is True, res
    assert present == 1, present                   # nothing marked absent


def t_list_sweep_marks_gone_absent_not_delete():
    fresh()
    insert("Stays", eid="700001")
    insert("Goes", eid="700002")
    real = fetch.fetch_list
    fetch.fetch_list = lambda: [{"name": "Stays", "employee_id": "700001",
                                 "email": "s@srmist.edu.in"} for _ in range(60)]
    try:
        refresh.refresh_list()
        st = store.stats(_CONN)
    finally:
        fetch.fetch_list = real
    assert st["total"] == 2 and st["absent"] == 1, st


def t_detail_budget_is_cold_then_warm():
    fresh()
    for i in range(10):
        insert(f"P{i}", phone="9355062810" if i < 2 else "")
    assert refresh._detail_budget(_CONN) == refresh.DETAIL_BUDGET_COLD, \
        "2 of 10 phones must read as a cold mirror"
    _CONN.execute("UPDATE faculty SET phone='9355062810'")
    assert refresh._detail_budget(_CONN) == refresh.DETAIL_BUDGET


def t_kick_backs_off_after_a_failed_attempt():
    fresh()
    store.meta_set(_CONN, "list_refreshed_at", 0)                 # never succeeded
    store.meta_set(_CONN, "list_attempt_at", int(time.time()))    # but just tried
    assert refresh._due(_CONN)[0] is False, "a failed sweep was due again immediately"
    store.meta_set(_CONN, "list_attempt_at", 0)                   # backoff expired
    started = []
    real = refresh.threading.Thread
    refresh.threading.Thread = lambda **kw: type(
        "T", (), {"start": lambda self: started.append(1)})()
    try:
        assert refresh._due(_CONN)[0] is True
        assert refresh.kick_if_stale(_CONN) is True
    finally:
        refresh.threading.Thread = real
        if refresh._RUNNING.locked():     # the fake start never ran run()'s finally
            refresh._RUNNING.release()
    assert started == [1], started


def t_detail_url_comes_from_the_sitemap():
    """A slug with no URL must use the sitemap's department path, not /faculty/<slug>."""
    fresh()
    insert("Dept Person", eid="700003")
    _CONN.execute("UPDATE faculty SET slug='dept-person' WHERE employee_id='700003'")
    real_sitemap, real_fetch = fetch.sitemap_detail_urls, fetch.fetch_profile
    seen = []
    fetch.sitemap_detail_urls = lambda: [
        "https://www.srmup.in/academics/departments/management-studies/faculty/dept-person"]

    def fake(url):
        seen.append(url)
        return {"full_name": "Dept Person", "employee_id": "700003",
                "contact": "+91 93550 62899"}
    fetch.fetch_profile = fake
    try:
        refresh.refresh_details(limit=5)
        phone = _CONN.execute(
            "SELECT phone FROM faculty WHERE employee_id='700003'").fetchone()["phone"]
    finally:
        fetch.sitemap_detail_urls, fetch.fetch_profile = real_sitemap, real_fetch
    assert seen and "management-studies" in seen[0], seen
    assert phone == "9355062899", phone


def t_refresh_details_persists():
    """The bug that shipped once: profiles written on a connection that never committed."""
    fresh()
    insert("Persist Me", eid="700004")
    _CONN.execute("UPDATE faculty SET slug='persist-me' WHERE employee_id='700004'")
    real_sitemap, real_fetch = fetch.sitemap_detail_urls, fetch.fetch_profile
    fetch.sitemap_detail_urls = lambda: []
    fetch.fetch_profile = lambda url: {"full_name": "Persist Me", "employee_id": "700004",
                                       "contact": "9355062800",
                                       "about": {"summary": "hello"}}
    try:
        refresh.refresh_details(limit=5)
        r = _CONN.execute("SELECT phone, profile_json FROM faculty"
                          " WHERE employee_id='700004'").fetchone()
    finally:
        fetch.sitemap_detail_urls, fetch.fetch_profile = real_sitemap, real_fetch
    assert r["phone"] == "9355062800", r["phone"]
    assert "hello" in (r["profile_json"] or ""), r["profile_json"][:60]


# ---- one slice at a time, and the clocks that prove what happened ---------
def t_single_flight_covers_the_detail_slice():
    """Hold the detail stage, kick again: the second kick must not enter."""
    fresh()
    now = int(time.time())
    store.meta_set(_CONN, "list_refreshed_at", now)        # the list is not due
    store.meta_set(_CONN, "list_attempt_at", now)
    store.meta_set(_CONN, "detail_refreshed_at", 0)        # the details are
    store.meta_set(_CONN, "detail_attempt_at", 0)
    entered, release, calls = threading.Event(), threading.Event(), []
    real = refresh.refresh_details

    def held(limit=0, now=None):
        calls.append(limit)
        entered.set()
        assert release.wait(5), "the test never released the detail stage"
        return {"due": 0, "done": 0}

    refresh.refresh_details = held
    try:
        assert refresh.kick_if_stale(_CONN) is True, "the kick refused to start"
        assert entered.wait(5), "the detail stage never started"
        assert refresh._RUNNING.locked(), "the lock does not span the detail stage"
        assert refresh.kick_if_stale(_CONN) is False, \
            "a second kick entered while the detail slice was in flight"
        release.set()
        deadline = time.time() + 5
        while refresh._RUNNING.locked() and time.time() < deadline:
            time.sleep(0.01)
    finally:
        refresh.refresh_details = real
        release.set()
        if refresh._RUNNING.locked():
            refresh._RUNNING.release()
    assert len(calls) == 1, f"{len(calls)} detail slices ran, expected 1"
    assert not refresh._RUNNING.locked(), "the lock leaked past the detail stage"


def t_lock_released_when_the_detail_stage_raises():
    fresh()
    now = int(time.time())
    store.meta_set(_CONN, "list_refreshed_at", now)
    store.meta_set(_CONN, "detail_refreshed_at", 0)
    store.meta_set(_CONN, "detail_attempt_at", 0)
    real = refresh.refresh_details

    def boom(limit=0, now=None):
        raise RuntimeError("slice exploded")

    refresh.refresh_details = boom
    try:
        assert refresh.kick_if_stale(_CONN) is True
        deadline = time.time() + 5
        while refresh._RUNNING.locked() and time.time() < deadline:
            time.sleep(0.01)
    finally:
        refresh.refresh_details = real
        if refresh._RUNNING.locked():
            refresh._RUNNING.release()
    assert not refresh._RUNNING.locked(), "a failed detail stage leaked the lock"


def t_lock_released_when_thread_start_fails():
    fresh()
    store.meta_set(_CONN, "list_refreshed_at", 0)
    store.meta_set(_CONN, "list_attempt_at", 0)
    real = refresh.threading.Thread

    class NoThread:
        def __init__(self, **kw):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    refresh.threading.Thread = NoThread
    try:
        try:
            refresh.kick_if_stale(_CONN)
        except RuntimeError:
            pass
        else:
            raise AssertionError("a failed thread launch must propagate")
    finally:
        refresh.threading.Thread = real
        if refresh._RUNNING.locked():
            refresh._RUNNING.release()
    assert not refresh._RUNNING.locked(), "a failed thread launch leaked the lock"


def t_failed_detail_keeps_last_good_clock():
    """A 404 must not date the CV it failed to replace, nor name it in the log."""
    fresh()
    metrics.reset()
    old = int(time.time()) - 40 * 86400            # stale data, but REAL data
    insert("Last Good", eid="700011")
    _CONN.execute("UPDATE faculty SET slug='last-good', profile_json=?,"
                  " profile_fetched_at=? WHERE employee_id='700011'",
                  ('{"about": {"summary": "real"}}', old))
    real_sitemap, real_fetch = fetch.sitemap_detail_urls, fetch.fetch_profile
    fetch.sitemap_detail_urls = lambda: []

    def boom(url):
        # Exactly what requests raises: the URL, and the slug inside it.
        raise RuntimeError(f"404 Client Error: Not Found for url: {url}")

    fetch.fetch_profile = boom
    now = old + refresh.DETAIL_TTL_S + 60
    captured = _Captured()
    refresh.log.addHandler(captured)
    try:
        res = refresh.refresh_details(limit=5, now=now)
        failed = metrics.get("onesrm_faculty_refresh_total", stage="detail", outcome="failed")
        r = _CONN.execute("SELECT profile_fetched_at, profile_attempt_at, profile_json"
                          " FROM faculty WHERE employee_id='700011'").fetchone()
        inside = refresh.refresh_details(limit=5, now=now + 60)
        after = refresh.refresh_details(limit=5, now=now + refresh.DETAIL_TTL_S + 120)
    finally:
        refresh.log.removeHandler(captured)
        fetch.sitemap_detail_urls, fetch.fetch_profile = real_sitemap, real_fetch
    assert res["done"] == 0, res
    assert r["profile_fetched_at"] == old, "a failed fetch moved the last-good clock"
    assert r["profile_attempt_at"] == now, r["profile_attempt_at"]
    assert "real" in r["profile_json"], "the usable profile was lost"
    assert inside["due"] == 0, "the failed row was re-requested inside its retry window"
    assert after["due"] == 1, "the retry never became due again"
    assert failed == 1, f"{failed} failed detail fetches recorded, expected 1"
    assert metrics.get("onesrm_faculty_refresh_total",
                       stage="detail", outcome="committed") == 0
    leaks = [line for line in captured.lines if "srmup" in line or "last-good" in line]
    assert not leaks, f"the failure log named the person or the upstream URL: {leaks}"


def t_good_detail_stamps_both_clocks():
    fresh()
    metrics.reset()
    insert("Fresh Person", eid="700017")
    _CONN.execute("UPDATE faculty SET slug='fresh-person' WHERE employee_id='700017'")
    real_sitemap, real_fetch = fetch.sitemap_detail_urls, fetch.fetch_profile
    fetch.sitemap_detail_urls = lambda: []
    fetch.fetch_profile = lambda url: {"full_name": "Fresh Person", "employee_id": "700017",
                                       "about": {"summary": "materialised"}}
    now = int(time.time()) - 3600
    try:
        res = refresh.refresh_details(limit=5, now=now)
        r = _CONN.execute("SELECT profile_fetched_at, profile_attempt_at FROM faculty"
                          " WHERE employee_id='700017'").fetchone()
        st = store.stats(_CONN)
    finally:
        fetch.sitemap_detail_urls, fetch.fetch_profile = real_sitemap, real_fetch
    assert res == {"due": 1, "done": 1}, res
    assert (r["profile_fetched_at"], r["profile_attempt_at"]) == (now, now), tuple(r)
    assert st["detail_refreshed_at"] == now, st["detail_refreshed_at"]
    assert st["detail_attempt_at"] == now, st["detail_attempt_at"]
    assert metrics.get("onesrm_faculty_refresh_total",
                       stage="detail", outcome="committed") == 1


def t_truncated_list_stamps_rejection_only():
    """A truncated payload: refusal recorded, success stamp unmoved, nobody absent."""
    fresh()
    metrics.reset()
    insert("Real Person")
    store.meta_set(_CONN, "list_refreshed_at", 111)
    store.meta_set(_CONN, "list_attempt_at", 0)
    store.meta_set(_CONN, "detail_refreshed_at", int(time.time()))   # no slice needed
    real_fetch, real_details = fetch.fetch_list, refresh.refresh_details
    fetch.fetch_list = lambda: [{"name": f"x{i}", "employee_id": str(i)} for i in range(3)]
    refresh.refresh_details = lambda limit=0, now=None: {"due": 0, "done": 0}
    try:
        assert refresh.kick_if_stale(_CONN) is True, "the list was due and nothing started"
        deadline = time.time() + 5
        while refresh._RUNNING.locked() and time.time() < deadline:
            time.sleep(0.01)
        st = store.stats(_CONN)
    finally:
        fetch.fetch_list, refresh.refresh_details = real_fetch, real_details
        if refresh._RUNNING.locked():
            refresh._RUNNING.release()
    assert st["list_refreshed_at"] == 111, "a truncated payload moved the success stamp"
    assert st["list_rejected_at"] > 0, "the refusal left no evidence"
    assert (st["present"], st["absent"]) == (1, 0), "a truncated payload marked people absent"
    assert metrics.get("onesrm_faculty_refresh_total",
                       stage="list", outcome="rejected") == 1
    assert metrics.get("onesrm_faculty_refresh_total",
                       stage="list", outcome="committed") == 0


def t_chunk_failure_keeps_earlier_chunks_and_no_absence():
    fresh()
    metrics.reset()
    insert("Old Timer", eid="800001")
    store.meta_set(_CONN, "list_refreshed_at", 111)
    real_fetch, real_apply = fetch.fetch_list, merge.apply
    rows = [{"name": f"Person {i:03d}", "employee_id": f"9{i:05d}"}
            for i in range(refresh.CHUNK * 2 + 10)]
    fetch.fetch_list = lambda: rows

    def flaky(conn, rec, source, now=None):
        if rec["name"] == "Person 045":            # first row of the SECOND chunk
            raise RuntimeError("disk I/O error")
        return real_apply(conn, rec, source, now)

    merge.apply = flaky
    try:
        try:
            refresh.refresh_list(now=1000)
        except RuntimeError:
            pass
        else:
            raise AssertionError("a chunk failure must propagate, not be swallowed")
        st = store.stats(_CONN)
    finally:
        fetch.fetch_list, merge.apply = real_fetch, real_apply
    assert st["total"] == refresh.CHUNK + 1, \
        f"{st['total']} rows: the first chunk should have committed"
    assert st["list_refreshed_at"] == 111, "a partial sweep moved the success stamp"
    assert st["absent"] == 0, "a partial sweep marked people absent"
    assert metrics.get("onesrm_faculty_refresh_total",
                       stage="list", outcome="committed") == 0


def t_migration_24_resets_unbacked_clocks():
    """Pre-24 database: a clock with no profile behind it is unknown, not fresh."""
    path = os.path.join(tempfile.mkdtemp(prefix="fac-mig-"), "srm.db")
    c = sqlite3.connect(path, isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        migrate_db(c)
        c.execute("ALTER TABLE faculty DROP COLUMN profile_attempt_at")   # pre-24 shape
        c.execute("DELETE FROM schema_version WHERE version=24")
        c.execute("INSERT INTO faculty(name, name_norm) VALUES('Backed','backed')")
        c.execute("INSERT INTO faculty(name, name_norm) VALUES('Polluted','polluted')")
        c.execute("UPDATE faculty SET profile_json='{\"about\":{\"summary\":\"real\"}}',"
                  " profile_fetched_at=111 WHERE name_norm='backed'")
        c.execute("UPDATE faculty SET profile_fetched_at=222 WHERE name_norm='polluted'")
        migrate_db(c)
        backed = c.execute("SELECT profile_fetched_at, profile_attempt_at, profile_json"
                           " FROM faculty WHERE name_norm='backed'").fetchone()
        polluted = c.execute("SELECT profile_fetched_at, profile_attempt_at FROM faculty"
                             " WHERE name_norm='polluted'").fetchone()
        version = c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    finally:
        c.close()
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    assert version == 24, version
    assert tuple(backed) == (111, 0, '{"about":{"summary":"real"}}'), tuple(backed)
    assert tuple(polluted) == (0, 0), "an unbacked failure stamp survived as freshness"


def t_profile_age_reports_last_good_only():
    fresh()
    insert("Backed Person", eid="700012")
    insert("Never Fetched", eid="700013")
    _CONN.execute("UPDATE faculty SET profile_json='{\"about\":{\"summary\":\"real\"}}',"
                  " profile_fetched_at=? WHERE employee_id='700012'",
                  (int(time.time()) - 2 * 86400,))
    backed = views_faculty._profile(_CONN, store.get(_CONN, "700012"), "zz9999")
    unknown = views_faculty._profile(_CONN, store.get(_CONN, "700013"), "zz9999")
    assert backed["profile_age"] == "2d ago", backed["profile_age"]
    assert unknown["profile_age"] == "", "a never-fetched row claimed an age"


def t_coverage_counts_only_backed_rows():
    fresh()
    insert("Has Data", eid="700014")
    insert("No Data", eid="700015")
    insert("Gone", eid="700016", present=0)
    _CONN.execute("UPDATE faculty SET profile_json='{\"about\":{}}'"
                  " WHERE employee_id='700014'")
    assert store.coverage(_CONN) == 0.5, store.coverage(_CONN)
    fresh()
    assert store.coverage(_CONN) == 0.0, "an empty mirror must not divide by zero"


CHECKS = [
    ("staff_names: modes stripped, spaces collapsed, placeholders dropped", t_staff_names),
    ("staff_names: an all-id-0 subject is nobody", t_staff_names_all_zero_subject_skipped),
    ("best: accepts a name with a middle name missing", t_best_accepts_missing_middle_name),
    ("best: refuses two people who share a first name", t_best_refuses_shared_first_name),
    ("best: accepts the titled spelling of a name", t_best_accepts_titled_name),
    ("roster: adds only the people srmup does not have", t_roster_adds_only_unknown_people),
    ("roster: runs twice, adds once", t_roster_is_idempotent),
    ("roster: a stub is absent, with no dept and no phone", t_roster_stub_is_absent_and_nameless_dept),
    ("your teachers: every name on the form resolves", t_your_teachers_shows_every_named_teacher),
    ("sweep: a truncated payload changes nothing", t_truncated_payload_changes_nothing),
    ("sweep: a dropped person goes absent, never deleted", t_list_sweep_marks_gone_absent_not_delete),
    ("details: the budget is cold on a bare mirror, warm after", t_detail_budget_is_cold_then_warm),
    ("kick: a failed attempt backs off instead of re-firing", t_kick_backs_off_after_a_failed_attempt),
    ("details: the sitemap supplies the URL a slug lacks", t_detail_url_comes_from_the_sitemap),
    ("details: a fetched profile is committed, not lost", t_refresh_details_persists),
    ("kick: one lock spans the detail slice, and it is released",
     t_single_flight_covers_the_detail_slice),
    ("kick: a failing detail stage still releases the lock",
     t_lock_released_when_the_detail_stage_raises),
    ("kick: a failed thread launch releases the lock", t_lock_released_when_thread_start_fails),
    ("details: a failed fetch keeps the last-good clock and backs off",
     t_failed_detail_keeps_last_good_clock),
    ("details: a stored profile stamps both clocks", t_good_detail_stamps_both_clocks),
    ("sweep: a truncated payload stamps only the rejection", t_truncated_list_stamps_rejection_only),
    ("sweep: a chunk failure commits earlier chunks, no success stamp, no absence",
     t_chunk_failure_keeps_earlier_chunks_and_no_absence),
    ("migration 24: unbacked clocks become unknown, backed ones stay",
     t_migration_24_resets_unbacked_clocks),
    ("profile age: only real data gets a date", t_profile_age_reports_last_good_only),
    ("coverage: only backed rows count", t_coverage_counts_only_backed_rows),
]


def main():
    for name, fn in CHECKS:
        check(name, fn)
    print(f"\n{TOTAL - FAILS}/{TOTAL} passed")
    shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
