"""Hourwise join — self-contained suite (temp DATA_DIR, seeded in-test).

Covers the join contract (DESIGN-followed grid, "Hourly Attendance"):
weekday match against the user's group slots, missing hour key = no class
(never an absence), OD never counted as absent, slot-miss fallback (NULL code
/ CL / custom / no row) = state kept but no subject name, period 7 unknown
when the timetable has one (never a state), weekend rows unnamed, the
per-subject cross-check vs fixtures/scope-attendance-subject.txt (tolerance
±1, documented in test_cross_check_subject_totals), the month grid shape, and
the gate: OFF / empty scope / no group all render the Absences card exactly
as on main (chip text asserted verbatim) with no detailed section.

Fixture rows = tests/fixtures/scope-attendance-hour.txt (byte-copy of the
mission's LIVE getHourwiseAttendance output); slots = the seeded group's
timetable (GRID fit, shared with scripts/seed_hourwise.py).
"""
import importlib.util
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]  # tests/unit -> repo root


@pytest.fixture
def hw(app, monkeypatch):
    """Seed one account + timetable group; return the pure join and client."""
    from app import app as A
    from app.app import _hourwise_data, hourwise_view
    from app.db import day_slots, group_id, group_subjects

    # the seed module is the single source of GRID + fixture wiring (dev server too)
    spec = importlib.util.spec_from_file_location("seed_hourwise", REPO / "scripts" / "seed_hourwise.py")
    seedmod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seedmod)

    netid = "zzhw01"
    fix_rows = seedmod.load_hourwise_rows()          # 61 fixture rows + 3 probes
    portal = {s["subjectcode"]: int(s["absent"]) for s in seedmod.load_subjects()}
    seedmod.seed(netid)
    gk = A._group_key(seedmod.PERSONAL)
    client = A.app.test_client()
    client.set_cookie("srm_session", A.make_session_token(netid))
    slots = day_slots(gk)                            # the seeded group's slots
    custom = {r[0] for r in group_subjects(group_id(gk)) if r[3] and r[0]}
    join = hourwise_view(fix_rows, slots, custom)    # pure join over fixture rows

    def get(env=None):
        if env is None:
            monkeypatch.delenv("SCOPE_FEATURES", raising=False)
        else:
            monkeypatch.setenv("SCOPE_FEATURES", env)
        return client.get("/attendance").get_data(as_text=True)

    return type("HW", (), {
        "A": A, "netid": netid, "gk": gk, "client": client, "slots": slots,
        "custom": custom, "join": join, "fix_rows": fix_rows, "portal": portal,
        "hourwise_data": _hourwise_data, "hourwise_view": hourwise_view,
        "by_label": {m["label"]: m for m in join["months"]}, "get": staticmethod(get),
    })


def _day(join, date):
    """The grid row for a `dd Mon` date, whatever month it sits in."""
    for m in join["months"]:
        for d in m["days"]:
            if d["date"] == date:
                return d
    raise AssertionError(f"no grid row for {date}")


def _cell(join, date, n):
    return next(c for c in _day(join, date)["cells"] if c["n"] == n)


def _all_days(join):
    return [d for m in join["months"] for d in m["days"]]


# ── join rules ──────────────────────────────────────────────────────────────
def test_fixture_weekday_match(hw):
    """Every A cell joins the group's slot for that weekday + period."""
    # 15-Oct-2026 = Thursday, Thu p1 = 21CSC201J
    c = _cell(hw.join, "15 Oct", 1)
    assert c["state"] == "A" and c["code"] == "21CSC201J", c
    assert "DATA STRUCTURES AND ALGORITHMS" in c["subject"], c
    # 14-Oct-2026 = Wednesday: h1 = Wed p1 (OS), h2 = Wed p2 (MATH)
    assert _cell(hw.join, "14 Oct", 1)["code"] == "21CSC202J", _cell(hw.join, "14 Oct", 1)
    assert _cell(hw.join, "14 Oct", 2)["code"] == "21MAB206T", _cell(hw.join, "14 Oct", 2)
    # every A cell in the grid is an hour the scope row literally says "A"
    rows = {r["attendancedate"]: r for r in hw.fix_rows if "attendancedate" in r}
    disp = {datetime.strptime(d, "%d-%b-%Y").strftime("%d %b"): r for d, r in rows.items()}
    for m in hw.join["months"]:
        for d in m["days"]:
            for c in d["cells"]:
                if c["state"] == "A":
                    assert disp[d["date"]]["h%d" % c["n"]] == "A", (d["date"], c)


def test_missing_key_no_class(hw):
    """Missing hour key = no class scheduled: empty cell, never P or A."""
    out = hw.hourwise_view([{"attendancedate": "09-Nov-2026", "h1": "A"}], hw.slots, hw.custom)
    day = out["months"][0]["days"][0]
    assert day["date"] == "09 Nov" and day["cells"][0]["state"] == "A", day
    assert all(c["state"] is None for c in day["cells"][1:]), day["cells"]
    # fixture 10-Oct has NO h4 key -> h4 empty, and never named
    assert _cell(hw.join, "10 Oct", 4)["state"] is None, _cell(hw.join, "10 Oct", 4)


def test_od_never_absent(hw):
    """OD is on-duty, not an absence: its own state, counted separately."""
    assert _cell(hw.join, "05 Nov", 1)["state"] == "OD", _cell(hw.join, "05 Nov", 1)
    assert _cell(hw.join, "05 Nov", 2)["state"] == "A", _cell(hw.join, "05 Nov", 2)
    nov = [m for m in hw.join["months"] if any(d["date"] == "05 Nov" for d in m["days"])][0]
    assert nov["od"] >= 1, nov


def test_slot_miss_bare_fallback(hw):
    """NULL code / CL / custom / no slot row -> state kept, name dropped."""
    slots = {"Monday": {1: {"code": "", "name": "JUNK"},
                        2: {"code": "CL", "name": "CLASS IN CHARGE"},
                        3: {"code": "CCLAB99", "name": "CLOUD COMPUTING LAB"}}}
    row = [{"attendancedate": "12-Oct-2026", "h1": "A", "h2": "A",
            "h3": "A", "h4": "A"}]  # 12-Oct-2026 = Monday; h4 has no slot row
    out = hw.hourwise_view(row, slots, custom={"CCLAB99"})
    cells = out["months"][0]["days"][0]["cells"]
    assert [c["state"] for c in cells] == ["A"] * 4, cells
    assert all(c["subject"] is None for c in cells), cells
    assert cells[0]["title"].endswith("no subject on the timetable"), cells[0]


def test_period7_unknown(hw):
    """SCOPE has no h7: a legacy Thu-p7 timetable slot must never name it —
    the probe row's h7 is empty and unnamed, and the h7 column stays empty
    for every other date (a junk h7 value is not a state either)."""
    assert hw.slots.get("Thursday", {}).get(7), "seed must carry the legacy p7 slot"
    c = _cell(hw.join, "06 Nov", 7)
    assert c["state"] is None and c["subject"] is None, c
    assert all(_cell(hw.join, d["date"], 7)["state"] is None for d in _all_days(hw.join)), \
        "h7 never a state"
    out = hw.hourwise_view([{"attendancedate": "09-Nov-2026", "h7": "A"}], hw.slots, hw.custom)
    assert out["months"][0]["days"][0]["cells"][-1]["state"] is None, out["hours"]


def test_weekend_row_unnamed(hw):
    """Saturday row: states render, but no weekday slots -> no subject name."""
    day = _day(hw.join, "10 Oct")  # 2026-10-10 = Saturday
    assert [c["state"] for c in day["cells"][:6]] == ["A", "A", "A", None, "A", "A"], day
    assert all(c["subject"] is None for c in day["cells"]), day


def test_cross_check_subject_totals(hw):
    """Joined A-count per subjectcode within ±1 of attendance-subject totals.

    Tolerance ±1 because the portal counts may include hours outside timetable
    scope (Saturday classes + CL have no Mon-Fri slot: the fixture's 34 A
    hours minus 6 Saturday hours = 28 joinable vs the portal's 35 total).
    CL is deliberately excluded from the ±1 loop and asserted joined==0:
    class-in-charge is never on a timetable (join spec: bare-hN fallback),
    so its portal count (2) can never be joined — the >1 delta is explained,
    not investigated away. Any OTHER >1 delta fails the suite.
    """
    with open(REPO / "tests" / "fixtures" / "scope-attendance-hour.txt") as f:
        fixture_only = json.load(f)  # 61 LIVE rows — probes excluded
    fx = hw.hourwise_view(fixture_only, hw.slots, hw.custom)
    joined = Counter()
    for m in fx["months"]:
        for d in m["days"]:
            for c in d["cells"]:
                if c["state"] == "A" and c["code"]:
                    joined[c["code"]] += 1
    assert set(joined) <= set(hw.portal), f"invented codes: {set(joined) - set(hw.portal)}"
    lines = []
    for code, portal_n in sorted(hw.portal.items()):
        got = joined.get(code, 0)
        delta = got - portal_n
        lines.append(f"  cross-check {code}: joined={got} portal={portal_n} delta={delta:+d}")
        if code == "CL":
            assert got == 0, "CL must never join (never on a timetable)"
        else:
            assert abs(delta) <= 1, f"{code} delta {delta:+d} > ±1\n" + "\n".join(lines)


def test_grid_shape(hw):
    """One entry per SCOPE month, days newest-first, 6 columns, closed states."""
    labels = sorted(m["label"] for m in hw.join["months"])
    raw = sorted({datetime.strptime(r["attendancedate"], "%d-%b-%Y").strftime("%b %Y")
                  for r in hw.fix_rows})
    assert labels == raw, ("labels", labels, "raw", raw)
    oct_m = hw.by_label["Oct 2026"]
    days = [datetime.strptime(d["full"], "%d %b %Y") for d in oct_m["days"]]
    assert days == sorted(days, reverse=True), "days must be newest-first"
    assert all(len(d["cells"]) == len(hw.join["hours"]) for d in _all_days(hw.join))
    assert all(c["n"] <= len(hw.join["hours"]) for d in _all_days(hw.join) for c in d["cells"])
    assert all(c["state"] in (None, "P", "A", "OD")
               for d in _all_days(hw.join) for c in d["cells"])
    # counts on the row summary are the grid's own cells, not a second source
    assert oct_m["a"] == sum(1 for d in oct_m["days"] for c in d["cells"] if c["state"] == "A")
    assert oct_m["p"] == sum(1 for d in oct_m["days"] for c in d["cells"] if c["state"] == "P")


def test_month_labels_follow_portal(hw):
    """Grid months run NEWEST-first; portal rows still supply wording + pct.

    The order used to be the portal's own list with strays appended, which put
    Aug between Jul and Sep — string order, not date order. The page opens the
    first month, so that order decided which month a reader saw.
    """
    out = hw.hourwise_view(hw.fix_rows, hw.slots, hw.custom, portal_months={
        "Oct / 2026": {"label": "Oct / 2026", "pct": 78},
        "Sep / 2026": {"label": "Sep / 2026", "pct": 71}})
    got = [m["label"] for m in out["months"]]
    assert got == ["Nov 2026", "Oct 2026", "Sep 2026", "Aug 2026", "Jul 2026"], got
    by = {m["label"]: m for m in out["months"]}
    # every month SCOPE reported still renders, nothing dropped for being early
    assert len(out["months"]) == len({d["full"][3:] for d in _all_days(hw.join)}), out["months"]
    # the portal's own wording and percentage ride on the matching month
    assert by["Oct 2026"]["side"] == "Oct / 2026" and by["Oct 2026"]["pct"] == 78
    assert by["Sep 2026"]["side"] == "Sep / 2026" and by["Sep 2026"]["pct"] == 71
    # a month the portal never reported renders under its own label, no pct
    assert by["Nov 2026"]["side"] == "Nov 2026" and by["Nov 2026"]["pct"] is None


# ── feature gate + render ───────────────────────────────────────────────────
def test_feature_off_no_join(hw, monkeypatch):
    monkeypatch.setenv("SCOPE_FEATURES", "off")
    assert hw.hourwise_data(hw.netid, hw.gk) is None, "feature off -> no join data"
    html = hw.client.get("/attendance").get_data(as_text=True)
    assert "Hourly Attendance" not in html, "section must be hidden"
    assert "15 Oct · 1h" in html, "old count chip must render verbatim"


def test_feature_on_grid_render(hw):
    html = hw.get(env="hourwise")
    data = hw.hourwise_data(hw.netid, hw.gk)
    assert data and data[3] > 0, data
    for want in (
        "Hourly Attendance",                       # section title
        'id="hourwise-months"',
        'data-month="Oct 2026"',                   # month dropdown row
        # the section's month rows come from SCOPE months, never the portal guard
        '<span class="hk-label">Oct 2026</span>',
        "hw-c hw-c-a",                             # absent cell (letter + tint)
        "hw-c hw-c-od",                            # on-duty cell
        'data-subject="DATA STRUCTURES AND ALGORITHMS (21CSC201J)"',  # the tap bubble's text
        "Thursday · 15 Oct 2026 · h1 · absent · DATA STRUCTURES AND ALGORITHMS (21CSC201J)",
    ):
        assert want in html, f"missing from render: {want}"
    assert re.search(r'<details class="hw-month" data-month="[^"]+" open>', html), \
        "the newest month must render open — a closed pane reads like a load failure"
    assert "Estimates" not in html, "the Estimates card is gone from the page"
    assert "Last 14 school days" not in html, "rejected strip must be gone"


def test_scope_empty_renders_as_today(hw):
    row = hw.A.db()
    saved = row.execute("SELECT scope_json FROM users WHERE netid=?", (hw.netid,)).fetchone()[0]
    row.execute("UPDATE users SET scope_json='{}' WHERE netid=?", (hw.netid,))
    row.commit()
    row.close()
    try:
        assert hw.hourwise_data(hw.netid, hw.gk) is None, "empty scope -> no join"
        html = hw.get(env="hourwise")
        assert "Hourly Attendance" not in html and "15 Oct · 1h" in html, \
            "empty scope must render today's Absences card unchanged"
    finally:
        row = hw.A.db()
        row.execute("UPDATE users SET scope_json=? WHERE netid=?", (saved, hw.netid))
        row.commit()
        row.close()


def test_no_group_renders_as_today(hw):
    from app.db import group_id

    row = hw.A.db()
    gid = group_id(hw.gk)
    saved = row.execute("SELECT day, period, subject_code, subject_name, location "
                        "FROM timetable_slots WHERE group_id=?", (gid,)).fetchall()
    row.execute("DELETE FROM timetable_slots WHERE group_id=?", (gid,))
    row.commit()
    row.close()
    try:
        assert hw.hourwise_data(hw.netid, hw.gk) is None, "no slots -> no join"
        html = hw.get(env="hourwise")
        assert "Hourly Attendance" not in html and "15 Oct · 1h" in html, \
            "no timetable group must render today's Absences card unchanged"
    finally:
        row = hw.A.db()
        row.executemany("INSERT INTO timetable_slots(group_id, day, period, subject_code,"
                        " subject_name, location, source) VALUES(?,?,?,?,?,?,'manual')",
                        [(gid, *r) for r in saved])
        row.commit()
        row.close()