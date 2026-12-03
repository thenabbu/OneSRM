"""One runnable check: timetable edit log (audit) + break-divider fix.

Covers: diff logging, no-op saves skipped, group (classmate) isolation,
401 when logged out, and timetable_html showing NO break divider after a
day's last class (hero + panels).

Self-contained: temp DATA_DIR, three seeded users, no server/network.
"""
import json
import time
from datetime import datetime as real_datetime

import pytest

PERSONAL_A = {"Program": "Computer Science and Engineering Cloud Computing [B.Tech]",
              "Batch": "2025", "Semester": "III SEMESTER", "Section": "A",
              "Student Name": "Test Student"}
PERSONAL_A2 = dict(PERSONAL_A, **{"Student Name": "Class Mate"})
PERSONAL_B = dict(PERSONAL_A, **{"Section": "B", "Student Name": "Other Section"})


@pytest.fixture
def editor(app, monkeypatch):
    """Archived editor's save/log path, enabled via its escape hatch."""
    monkeypatch.setenv("TIMETABLE_EDITOR", "enabled")
    c = app.db()
    for netid, pers in (("zz9999", PERSONAL_A), ("aa1111", PERSONAL_A2),
                        ("bb2222", PERSONAL_B)):
        c.execute("INSERT OR REPLACE INTO users(netid, password, personal_details_json, last_fetch) "
                  "VALUES(?, 'unused-by-tests', ?, ?)",
                  (netid, json.dumps(pers), int(time.time())))
    gk = app._group_key(PERSONAL_A)
    c.commit()
    c.close()

    cl = app.app.test_client()
    tok = {n: app.make_session_token(n) for n in ("zz9999", "aa1111", "bb2222")}
    return app, gk, cl, tok


SLOTS = {"Monday-1": {"code": "21CSC101T", "name": "DATA STRUCTURES"},
         "Tuesday-6": {"code": "21MAB206T", "name": "NUMERICAL METHODS"}}
SLOTS2 = dict(SLOTS, **{"Monday-1": {"code": "21CSC205T", "name": "OOPS"}})
SLOTS2.pop("Tuesday-6")   # drop a slot in the same save -> 'removed' action


def test_history_401_when_logged_out(editor):
    _app, _gk, cl, _tok = editor
    assert cl.get("/api/timetable/history").status_code == 401


def test_first_save_logs_entry(editor):
    app, _gk, cl, tok = editor
    cl.set_cookie("srm_session", tok["zz9999"])
    r = cl.post("/api/timetable", json={"slots": SLOTS, "custom_subjects": []})
    assert r.get_json().get("ok") is True, str(r.get_json())

    # a classmate sees the entry, sorted Monday first
    cl.set_cookie("srm_session", tok["aa1111"])
    e = cl.get("/api/timetable/history").get_json()
    ent = e.get("entries") or []
    assert len(ent) == 1, str(e)
    ch = ent[0]["changes"]
    assert ent[0]["netid"] == "zz9999" and ent[0]["name"] == "Test Student", str(ent[0])
    assert len(ch) == 2 and ch[0]["day"] == "Monday" and ch[0]["period"] == 1 \
        and ch[1]["day"] == "Tuesday", str(ch)
    assert ch[0]["action"] == "added" and ch[0]["to"]["code"] == "21CSC101T", str(ch[0])


def test_noop_save_not_logged(editor):
    _app, _gk, cl, tok = editor
    cl.set_cookie("srm_session", tok["zz9999"])
    cl.post("/api/timetable", json={"slots": SLOTS, "custom_subjects": []})
    # identical re-save by the classmate = no-op, not logged
    cl.set_cookie("srm_session", tok["aa1111"])
    r = cl.post("/api/timetable", json={"slots": SLOTS, "custom_subjects": []})
    e2 = cl.get("/api/timetable/history").get_json()
    assert r.get_json().get("ok") and len(e2["entries"]) == 1, str(e2)


def test_real_edit_logs_changed_and_removed(editor):
    _app, _gk, cl, tok = editor
    cl.set_cookie("srm_session", tok["zz9999"])
    cl.post("/api/timetable", json={"slots": SLOTS, "custom_subjects": []})
    # real edit by the classmate logs a 'changed' + 'removed' entry on top
    cl.set_cookie("srm_session", tok["aa1111"])
    cl.post("/api/timetable", json={"slots": SLOTS2, "custom_subjects": []})
    e3 = cl.get("/api/timetable/history").get_json()
    top = e3["entries"][0]
    assert len(e3["entries"]) == 2 and top["netid"] == "aa1111", str(e3["entries"])[:200]
    acts = {c["action"]: c for c in top["changes"]}
    ch = acts.get("changed", {})
    assert ch.get("from", {}).get("code") == "21CSC101T" \
        and ch.get("to", {}).get("code") == "21CSC205T", str(top["changes"])
    rm = acts.get("removed", {})
    assert rm.get("day") == "Tuesday" and rm.get("period") == 6 \
        and rm.get("from", {}).get("code") == "21MAB206T", str(top["changes"])


def test_other_section_isolated(editor):
    _app, _gk, cl, tok = editor
    cl.set_cookie("srm_session", tok["zz9999"])
    cl.post("/api/timetable", json={"slots": SLOTS, "custom_subjects": []})
    cl.set_cookie("srm_session", tok["bb2222"])
    e4 = cl.get("/api/timetable/history").get_json()
    assert e4.get("ok") is True and e4.get("entries") == [], str(e4)


def test_room_location_preservation(editor):
    # 6b) location preservation (fix 2026-10-05): the editor has no location
    # field, so every save used to wipe `location` for the whole group.
    app, gk, cl, tok = editor
    cl.set_cookie("srm_session", tok["zz9999"])
    cl.post("/api/timetable", json={"slots": SLOTS, "custom_subjects": []})
    # The old script had already saved SLOTS2 before this point; recreate that
    # state so the re-save below is a true no-op for Monday-1.
    cl.post("/api/timetable", json={"slots": SLOTS2, "custom_subjects": []})
    c = app.db()
    c.execute("UPDATE timetable_slots SET location='Lab C-4/5' "
              "WHERE group_id=(SELECT id FROM timetable_groups WHERE group_key=?) "
              "AND day='Monday' AND period=1", (gk,))
    c.commit()
    c.close()
    r = cl.post("/api/timetable", json={"slots": SLOTS2, "custom_subjects": []})  # no-op re-save
    loc = cl.get("/api/timetable").get_json()["slots"].get("Monday-1", {}).get("location")
    assert r.get_json().get("ok") is True and loc == "Lab C-4/5", str(loc)
    slots3 = dict(SLOTS2, **{"Monday-1": {"code": "21CSC301T", "name": "DBMS"}})
    cl.post("/api/timetable", json={"slots": slots3, "custom_subjects": []})
    loc2 = cl.get("/api/timetable").get_json()["slots"].get("Monday-1", {}).get("location")
    assert loc2 == "", str(loc2)


@pytest.fixture
def break_days(editor):
    """Monday P1..P7, Tuesday P1,P2, Wednesday P3 only."""
    app, gk, cl, tok = editor
    cl.set_cookie("srm_session", tok["zz9999"])
    cl.post("/api/timetable", json={"slots": SLOTS, "custom_subjects": []})
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    c.execute("DELETE FROM timetable_slots WHERE group_id=?", (gid,))
    for day, periods in (("Monday", range(1, 8)), ("Tuesday", (1, 2)), ("Wednesday", (3,))):
        for p in periods:
            c.execute("INSERT INTO timetable_slots(group_id,day,period,subject_code,subject_name) "
                      "VALUES(?,?,?,?,?)", (gid, day, p, f"CODE{p}", f"Subject {p}"))
    c.commit()
    c.close()
    return app, gk, cl, tok


def test_break_dividers_follow_class_blocks(break_days):
    app, gk, _cl, _tok = break_days
    html = app.timetable_html(gk)
    parts = html.split('<div class=day-panel id=panel-')
    panels = {}
    for p in parts[1:]:
        day = p[:p.index(">")]
        panels[day] = p
    assert panels.get("Monday", "").count("tt-brk") == 3, \
        str(panels.get("Monday", "")[:120])
    assert "tt-brk" not in panels.get("Tuesday", ""), str(panels.get("Tuesday", ""))
    assert "tt-brk" not in panels.get("Wednesday", ""), str(panels.get("Wednesday", ""))


# 8) hero: break only when a class follows it that day (pinned clock)
class FakeDT(real_datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(*FakeDT._now)


def test_hero_break_only_between_classes(break_days, monkeypatch):
    app, gk, _cl, _tok = break_days
    monkeypatch.setattr(app, "datetime", FakeDT)
    FakeDT._now = (2026, 9, 28, 11, 15)   # Monday 11:15 — mid-break, P3 at 11:20 follows
    h = app.timetable_html(gk)
    assert "On Break" in h and "Until 11:20" in h, h[:200]

    FakeDT._now = (2026, 9, 29, 15, 55)   # Tuesday 15:55 — last class was P2 at 11:10
    h = app.timetable_html(gk)
    assert "On Break" not in h and "Done for today" in h, h[:200]