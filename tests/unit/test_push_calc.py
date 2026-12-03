"""Pure due-calculation spec (no I/O): window edges, block collapsing,
rooms, timezone, idempotency/catch-up, TTL, message text."""
from datetime import datetime, timezone

from app.push_calc import IST, MAX_ATTEMPTS, Sub, blocks_for_day, due_reminders

MON = datetime(2026, 10, 5).date()          # a Monday


def at(h, m, s=0, tz=IST):
    return datetime(2026, 10, 5, h, m, s, tzinfo=tz)


OS = {"code": "21CSC202J", "name": "Operating Systems", "location": ""}
LAB = {"code": "21CSC202J", "name": "Operating Systems - Lab", "location": "Lab C-6/7"}
DSA = {"code": "21CSC201J", "name": "Data Structures and Algorithms", "location": ""}
NMA = {"code": "21MAB206T", "name": "Numerical Methods and Analysis", "location": ""}


# ── block collapsing ──────────────────────────────────────────────────
def test_block_collapsing():
    day = {1: dict(OS), 2: dict(OS), 3: dict(DSA), 4: dict(NMA), 5: dict(NMA)}
    # P4→P5 crosses lunch, P2→P3 crosses break; P4+P5 same code+name
    b = blocks_for_day("Monday", day, MON)
    assert len(b) == 4 and b[0].periods == (1, 2), [(x.code, x.periods) for x in b]
    assert b[0].start.strftime("%H:%M") == "09:30" and b[0].end.strftime("%H:%M") == "11:10", f"{b[0].start}-{b[0].end}"
    assert [x.periods for x in b[1:]] == [(3,), (4,), (5,)], [x.periods for x in b]


def test_break_never_merged():
    day2 = {2: dict(OS), 3: dict(OS)}           # same code+name across the 11:10 break
    b2 = blocks_for_day("Monday", day2, MON)
    assert len(b2) == 2, [x.periods for x in b2]


def test_same_code_different_name_not_merged():
    day3 = {1: dict(OS), 2: dict(LAB)}          # same code, lecture then lab
    b3 = blocks_for_day("Monday", day3, MON)
    assert len(b3) == 2, [x.name for x in b3]


def test_lab_run_merged_with_room():
    day4 = {1: dict(LAB), 2: dict(LAB)}         # the real live lab shape
    b4 = blocks_for_day("Monday", day4, MON)
    assert len(b4) == 1 and b4[0].location == "Lab C-6/7", b4[0].location if b4 else None


def test_room_taken_from_run_even_if_on_second_period():
    day5 = {1: dict(OS), 2: dict(OS, location="TP-401")}
    b5 = blocks_for_day("Monday", day5, MON)
    assert b5[0].location == "TP-401", b5[0].location


def test_gap_not_merged():
    day6 = {1: dict(OS), 3: dict(OS)}           # gap (P2 empty)
    assert len(blocks_for_day("Monday", day6, MON)) == 2


# ── due window edges ──────────────────────────────────────────────────
TT = {"G": {"Monday": {1: dict(OS), 2: dict(OS), 3: dict(DSA),
                      4: dict(NMA), 5: dict(NMA)}}}
SUB = Sub(id=1, netid="aa1111", group_key="G", lead_minutes=10)


def due(now, sent=None, subs=(SUB,), tt=TT):
    return due_reminders(now, subs, tt, sent or {})


def test_due_window_edges():
    d = due(at(9, 20))
    assert len(d) == 1 and d[0].block.start.strftime("%H:%M") == "09:30", len(d)
    assert len(due(at(9, 19, 59))) == 0, "not due 1s before start-lead"
    assert len(due(at(9, 29, 59))) == 1, "due 1s before start"
    assert len(due(at(9, 30))) == 0 and len(due(at(9, 30, 1))) == 0, "never due at/after start"
    assert len(due(at(9, 21, 15))) == 1, "catch-up: 75s past the lead mark still due"
    assert d[0].ttl == 600, d[0].ttl


def test_weekend_and_missing_timetable():
    sat = datetime(2026, 10, 10, 9, 25, tzinfo=IST)   # Saturday
    assert len(due(sat)) == 0, sat
    assert len(due(at(9, 25), tt={})) == 0, "no timetable -> no reminders"
    assert len(due(at(9, 25), tt={"OTHER": TT["G"]})) == 0, "unknown group_key -> no reminders"


# ── timezone: same instant expressed in UTC ──────────────────────────
def test_timezone_utc_and_naive_now():
    d_utc = due(datetime(2026, 10, 5, 5, 45, tzinfo=timezone.utc))   # = 11:15 IST
    assert any(r.block.start.strftime("%H:%M") == "11:20" for r in d_utc), [r.block.start.strftime("%H:%M") for r in d_utc]
    d_naive = due(datetime(2026, 10, 5, 9, 25))       # naive == read as IST
    assert len(d_naive) >= 1 and d_naive[0].block.start.strftime("%H:%M") == "09:30", len(d_naive)


# ── lead time per subscription ───────────────────────────────────────
def test_lead_applies_per_subscription():
    sub5 = Sub(id=2, netid="bb2222", group_key="G", lead_minutes=5)
    d_lead = due(at(9, 20), subs=(SUB, sub5))
    assert sorted(r.sub.id for r in d_lead) == [1], [(r.sub.id, r.block.start.strftime('%H:%M')) for r in d_lead]


# ── idempotency / sent log / retries ─────────────────────────────────
KEY = (1, "2026-10-05", at(9, 30).timestamp().__int__(), "21CSC202J")


def test_sent_log_and_retry_semantics():
    assert len(due(at(9, 25), sent={KEY: ("sent", 1, 7)})) == 0, "logged as sent -> no reminder"
    assert len(due(at(9, 25), sent={KEY: ("orphaned", 1, 7)})) == 0, "orphaned -> no retry (at-most-once)"
    assert len(due(at(9, 25), sent={KEY: ("skipped", 1, 7)})) == 0, "skipped -> no retry"
    r_fail = due(at(9, 25), sent={KEY: ("failed", 1, 7)})
    assert len(r_fail) == 1 and r_fail[0].retry and r_fail[0].row_id == 7, r_fail[:1]
    assert len(due(at(9, 25), sent={KEY: ("failed", MAX_ATTEMPTS, 7)})) == 0, "attempts exhausted -> no retry"
    assert len(due(at(9, 30), sent={KEY: ("failed", 1, 7)})) == 0, "retry still never after start"


def test_subject_change_is_a_new_key():
    day_swap = {1: dict(OS, code="21CSC301T"), 2: dict(OS, code="21CSC301T")}   # slot swapped OS -> DBMS
    r_swap = due(at(9, 25), sent={KEY: ("sent", 1, 7)}, tt={"G": {"Monday": day_swap}})
    assert len(r_swap) == 1 and r_swap[0].block.code == "21CSC301T", [r.block.code for r in r_swap]


# ── message text ──────────────────────────────────────────────────────
def test_message_text():
    d = due(at(9, 20))
    m = d[0].message(at(9, 25))
    assert m["title"] == "Operating Systems · 09:30", m["title"]
    assert m["body"] == "in 5 min", m["body"]   # real 'in N min' (not the lead)
    assert m.get("image") is None, m.get("image")
    assert "Lab" not in m["body"] and "Room not set" not in m["body"], m["body"]


def test_message_room_and_tag_and_deep_link():
    d = due(at(9, 20))
    m = d[0].message(at(9, 25))
    day_lab = {1: dict(LAB), 2: dict(LAB)}
    m3 = due(at(9, 25), tt={"G": {"Monday": day_lab}})[0].message(at(9, 25))
    assert m3["body"].endswith(" · Lab C-6/7") and m3["title"].startswith("Operating Systems - Lab"), m3["body"]
    assert m["tag"] == "cls-2026-10-05-" + str(int(at(9, 30).timestamp())) + "-21CSC202J", m["tag"]
    # The tap target must be a real route: `/#timetable` is the dashboard with a
    # fragment that selects nothing (hashes are gone since P3.1).
    assert m["url"] == "/timetable", m["url"]