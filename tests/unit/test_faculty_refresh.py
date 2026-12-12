"""Faculty refresh: the roster, the matching, the backoff, the URL resolution.

Run: PYTHONPATH=. DATA_DIR=$(mktemp -d) python tests/unit/test_faculty_refresh.py
Standalone like test_healthz.py; no network — fetch is replaced, never called.
"""
import json
import os
import shutil
import sys
import tempfile
import time

_TMP = tempfile.mkdtemp(prefix="fac-refresh-")
os.environ["DATA_DIR"] = _TMP
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from app.faculty import contract, fetch, refresh, search, store  # noqa: E402
from app.migrations import migrate_db  # noqa: E402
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
import sqlite3  # noqa: E402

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
]


def main():
    for name, fn in CHECKS:
        check(name, fn)
    print(f"\n{TOTAL - FAILS}/{TOTAL} passed")
    shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
