"""One runnable check: official portal timetable (formId 10) — parser,
offset grid, save/preserve contracts, editor stamp, push + render wiring.

Fixture: tests/fixtures/timetable_form10.html is the REAL portal response
(structure preserved), with every subject code/title swapped for fabricated
values — no netid, reg-no, or real section identity in the repo.

Offset contract: TIMETABLE_TIME_OFFSETS is derived so official+OFFSET == the
legacy SLOTS grid p1-6 exactly (the portal's clock is wrong by -60/-40 min
against real campus hours; see app.py near SLOTS). Set every offset to 0 in
ONE PR when the portal fixes its clock — test_offset_contract is what proves it.

Self-contained: temp DATA_DIR, seeded user, no server/network.
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent.parent / "fixtures" / "timetable_form10.html"


@pytest.fixture
def api(app):
    from app import app as A
    from app.push_calc import blocks_for_day

    A.blocks_for_day = blocks_for_day
    return A

PERSONAL = {"Program": "Computer Science and Engineering Cloud Computing [B.Tech]",
            "Batch": "2025", "Semester": "III SEMESTER", "Section": "A",
            "Student Name": "Test Student"}


@pytest.fixture
def tt(app, monkeypatch):
    # editor POST cases below exercise the TIMETABLE_EDITOR=enabled escape hatch
    # (default is archived — no user input on the portal-owned timetable)
    monkeypatch.setenv("TIMETABLE_EDITOR", "enabled")
    c = app.db()
    c.execute("INSERT OR REPLACE INTO users(netid,password,attendance_json,last_fetch,personal_details_json) "
              "VALUES('tt0001','unused-by-tests','{}',?,?)",
              (int(time.time()), json.dumps(PERSONAL)))
    c.commit()
    c.close()
    return app, app._group_key(PERSONAL)


# ── parser: real fixture structure ──────────────────────────────────────
@pytest.fixture
def parsed(api):
    return api.parse_timetable(FIXTURE.read_text())


def test_fixture_parses_to_dict(parsed):
    assert isinstance(parsed, dict)


def test_five_weekday_rows(parsed):
    assert sorted(parsed["grid"]) == ["Friday", "Monday", "Thursday", "Tuesday", "Wednesday"], \
        str(sorted(parsed["grid"]))


def test_six_periods(parsed):
    assert sorted(parsed["times"]) == [1, 2, 3, 4, 5, 6], str(sorted(parsed["times"]))


@pytest.mark.parametrize("period,want", [
    (1, "08:30-09:20"),
    (5, "13:30-14:20"),
    (6, "14:20-15:10"),
], ids=["p1 raw", "p5 normalized 24h", "p6 normalized 24h"])
def test_raw_times(parsed, period, want):
    assert parsed["times"][period] == want, str(parsed["times"][period])


def test_all_30_day_cells_filled(parsed):
    filled = sum(1 for d in parsed["grid"] for p in parsed["grid"][d] if parsed["grid"][d][p])
    assert filled == 30, str(filled)


def test_legend_codes_and_cl(parsed):
    assert len(parsed["legend"]) == 8 and "CL" in parsed["legend"], str(len(parsed["legend"]))


def test_legend_name_swapped(parsed):
    assert parsed["legend"].get("21CSC101T") == "SOFTWARE DESIGN PATTERNS", \
        str(parsed["legend"].get("21CSC101T"))


# parser states: clean-empty vs preserve vs drift
def test_no_tt_marker_clean_empty(api):
    assert api.parse_timetable('<div class="alert">No Time Table Found..!</div>') == []


@pytest.mark.parametrize("page", [
    "please wait youLogin",
    "",
], ids=["youLogin bounce", "empty html"])
def test_preserve_states(api, page):
    assert api.parse_timetable(page) is None


def test_bad_time_cell_preserves(api, parsed):
    bad = FIXTURE.read_text().replace("08:30-09:20", "quarter past", 1)
    assert api.parse_timetable(bad) is None


def test_inverted_range_preserves(api):
    bad = FIXTURE.read_text().replace("08:30-09:20", "10:20-09:20", 1)
    assert api.parse_timetable(bad) is None


def test_missing_day_row_preserves(api):
    # drop Friday's row entirely -> partial grid must preserve, not store a
    # 4-day week
    html = FIXTURE.read_text()
    fri = [tr for tr in re.findall(r"<tr[^>]*>.*?</tr>", html, re.S)
           if ">Friday</td>" in tr]
    no_fri = html
    for tr in fri:
        no_fri = no_fri.replace(tr, "", 1)
    assert api.parse_timetable(no_fri) is None


def test_short_day_row_preserves(api):
    # a day row with one cell missing -> None
    html = FIXTURE.read_text()
    m = re.search(r"(<tr>\s*<td[^>]*>Monday</td>)(.*?)(</tr>)", html, re.S)
    short = html[:m.start()] + m.group(1) + m.group(2).rsplit("<td", 1)[0] \
        + m.group(3) + html[m.end():]
    assert api.parse_timetable(short) is None


def test_contentless_grid_preserves(api):
    # all 5 day rows present but every cell blank: a published SHELL must not
    # wipe stored rows (review #1: contentless grid -> 30 rows deleted)
    blank = FIXTURE.read_text()
    for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"):
        m = re.search(r"(<tr>\s*<td[^>]*>" + day + r"</td>)(.*?)(</tr>)", blank, re.S)
        blank = (blank[:m.start()] + m.group(1)
                 + re.sub(r"<td[^>]*>.*?</td>", "<td></td>", m.group(2), flags=re.S)
                 + m.group(3) + blank[m.end():])
    assert api.parse_timetable(blank) is None


# ── grid resolver: official + offset == SLOTS p1-6 (the offset contract) ─
@pytest.fixture
def saved(tt, parsed):
    app, gk = tt
    res = {"personal": PERSONAL,
           "courses": [{"code": "21CSC101T", "name": "SOFTWARE DESIGN PATTERNS", "credits": 4}],
           "timetable": parsed}
    # no official data yet -> legacy grid identity
    assert app._tt_grid(gk) is app.SLOTS
    assert app._tt_grid("nope") is app.SLOTS
    app._save_timetable_group("tt0001", res)
    return app, gk, res


def test_save_writes_group_and_official_stamp(saved):
    app, gk, _res = saved
    c = app.db()
    row = c.execute("SELECT official_times, tt_fetched_at FROM timetable_groups "
                    "WHERE group_key=?", (gk,)).fetchone()
    n, n_off = c.execute("SELECT COUNT(*), SUM(source='official') FROM timetable_slots").fetchone()
    c.close()
    assert row is not None and row[1] > 0, str(row and row[1])
    assert n == 30 and n_off == 30, f"{n}/{n_off}"
    assert json.loads(row[0])["1"] == "08:30-09:20" \
        and json.loads(row[0])["6"] == "14:20-15:10", row[0][:60]


def test_offset_contract(saved):
    app, gk, _res = saved
    grid = app._tt_grid(gk)
    classes = [s for s in grid if s["type"] == "class"]
    exp = [(s["period"], s["start"], s["end"]) for s in app.SLOTS
           if s["type"] == "class" and s["period"] <= 6]
    got = [(s["period"], s["start"], s["end"]) for s in classes]
    assert got == exp, str(got)


def test_dividers_derived(saved):
    app, gk, _res = saved
    breaks = [s for s in app._tt_grid(gk) if s["type"] == "break"]
    got = [(b["start"], b["end"], b["name"]) for b in breaks]
    assert got == [("11:10", "11:20", "Break"), ("13:00", "14:10", "Lunch")], str(got)


def test_corrupt_official_times_falls_back_to_slots(saved):
    app, gk, _res = saved
    c = app.db()
    c.execute("UPDATE timetable_groups SET official_times=? WHERE group_key=?", ("{not json", gk))
    c.commit()
    c.close()
    assert app._tt_grid(gk) is app.SLOTS


def test_overlapping_corrected_periods_falls_back_to_slots(saved):
    app, gk, _res = saved
    c = app.db()
    c.execute("UPDATE timetable_groups SET official_times=? WHERE group_key=?",
              (json.dumps({"1": "08:30-09:20", "2": "09:00-10:10"}), gk))
    c.commit()
    c.close()
    assert app._tt_grid(gk) is app.SLOTS


def test_grid_restored_after_repair(saved, parsed):
    app, gk, _res = saved
    c = app.db()
    c.execute("UPDATE timetable_groups SET official_times=? WHERE group_key=?",
              (json.dumps({str(k): v for k, v in parsed["times"].items()}), gk))
    c.commit()
    c.close()
    assert len(app._tt_grid(gk)) > 0


def test_timetable_source_manual_forces_slots(saved, monkeypatch):
    app, gk, _res = saved
    monkeypatch.setattr(app, "TIMETABLE_SOURCE", "manual")
    assert app._tt_grid(gk) is app.SLOTS


# ── save contract: preserve + location carry-forward + hot-shape group ──
def test_hot_sync_no_timetable_preserves_rows(saved):
    app, _gk, _res = saved
    app._save_timetable_group("tt0001", {"personal": {}, "courses": []})
    c = app.db()
    n2 = c.execute("SELECT COUNT(*) FROM timetable_slots").fetchone()[0]
    c.close()
    assert n2 == 30, str(n2)


def test_unpublished_empty_preserves_rows(saved):
    app, _gk, _res = saved
    app._save_timetable_group("tt0001", {"personal": {}, "timetable": []})
    c = app.db()
    n3 = c.execute("SELECT COUNT(*) FROM timetable_slots").fetchone()[0]
    c.close()
    assert n3 == 30, str(n3)


def test_editor_location_survives_official_resync(saved):
    app, gk, res = saved
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    c.execute("UPDATE timetable_slots SET location='LT-3' "
              "WHERE group_id=? AND day='Monday' AND period=1", (gid,))
    c.commit()
    c.close()
    app._save_timetable_group("tt0001", res)
    c = app.db()
    loc = c.execute("SELECT location FROM timetable_slots WHERE day='Monday' AND period=1").fetchone()[0]
    c.close()
    assert loc == "LT-3", loc


# ── archive contract: no user input unless ops re-enables it ────────────
def test_editor_archived_by_default(saved, monkeypatch):
    app, _gk, _res = saved
    monkeypatch.delenv("TIMETABLE_EDITOR", raising=False)  # unset = shipped default
    cl = app.app.test_client()
    cl.set_cookie("srm_session", app.make_session_token("tt0001"))
    assert app._tt_editor_enabled() is False
    r = cl.post("/api/timetable", json={"slots": {}, "custom_subjects": []})
    assert r.status_code == 403, str(r.status_code)


def test_editor_enabled_reopens_save(saved, monkeypatch):
    app, _gk, _res = saved
    monkeypatch.setenv("TIMETABLE_EDITOR", "enabled")
    assert app._tt_editor_enabled() is True


# ── editor contract: manual stamp + official times cleared (same tx) ────
@pytest.fixture
def editor_saved(saved):
    app, gk, res = saved
    cl = app.app.test_client()
    cl.set_cookie("srm_session", app.make_session_token("tt0001"))
    r = cl.post("/api/timetable", json={
        "slots": {"Monday-1": {"code": "21CSC101T", "name": "SOFTWARE DESIGN PATTERNS"}},
        "custom_subjects": []})
    assert r.get_json().get("ok") is True, str(r.get_json())
    return app, gk, res, cl


def test_editor_rows_stamped_manual(editor_saved):
    app, gk, _res, _cl = editor_saved
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    src = c.execute("SELECT source FROM timetable_slots "
                    "WHERE group_id=? AND day='Monday' AND period=1", (gid,)).fetchone()
    times = c.execute("SELECT official_times, tt_fetched_at FROM timetable_groups WHERE id=?",
                      (gid,)).fetchone()
    c.close()
    assert src and src[0] == "manual", str(src)
    assert times == ("", 0) or times == (None, 0) or times[0] in ("", None), str(times)
    assert app._tt_grid(gk) is app.SLOTS


def test_sync_after_editor_restamps_official(editor_saved):
    app, gk, res, _cl = editor_saved
    app._save_timetable_group("tt0001", res)
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    src = c.execute("SELECT source FROM timetable_slots "
                    "WHERE group_id=? AND day='Monday' AND period=1", (gid,)).fetchone()
    c.close()
    assert src and src[0] == "official", str(src)
    assert [s for s in app._tt_grid(gk) if s["type"] == "class"][0]["start"] == "09:30"


# ── push: blocks_for_day uses the official-corrected clock ──────────────
def test_push_blocks_use_corrected_clock(saved, api):
    app, gk, _res = saved
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    day_slots = {r[0]: {"code": r[1], "name": r[2], "location": r[3] or ""}
                 for r in c.execute("SELECT period,subject_code,subject_name,location "
                                    "FROM timetable_slots WHERE group_id=? AND day='Monday'", (gid,))}
    c.close()
    blocks = api.blocks_for_day("Monday", day_slots, datetime.now().date(), gk)
    assert blocks and blocks[0].start.strftime("%H:%M") == "09:30", \
        str(blocks and blocks[0].start.strftime("%H:%M"))


def test_legacy_blocks_for_day_shape(saved, api):
    app, gk, _res = saved
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    day_slots = {r[0]: {"code": r[1], "name": r[2], "location": r[3] or ""}
                 for r in c.execute("SELECT period,subject_code,subject_name,location "
                                    "FROM timetable_slots WHERE group_id=? AND day='Monday'", (gid,))}
    c.close()
    assert isinstance(api.blocks_for_day("Monday", day_slots, datetime.now().date()), list)


# ── render: panels use the corrected grid, legacy p7 is gone ────────────
def test_render_uses_corrected_grid(saved):
    app, gk, _res = saved
    html = app.timetable_html(gk, attendance={})
    assert "09:30" in html
    assert "08:30" not in html
    assert "16:00" not in html


# ── attendance tiers (reference redesign 2026-10-30): the left rim became an
#    inline tag in the row tail — neutral comfortable / warn zero-margin / red
#    below 75. Same three tiers, same mapping, different node. ──
def _tier_for(html_rows, code):
    # the NAME leads the row and the code rides the subline, so match the code
    # anywhere in the segment rather than in the <b>
    for seg in html_rows:
        if code in seg:
            return ("danger" if "tt-tag--danger" in seg
                    else "warn" if "tt-tag--warn" in seg
                    else "ok" if "tt-tag--ok" in seg else "none")
    return "absent"


@pytest.mark.parametrize("index,want", [
    (0, "ok"),       # 100% → skip>0 → grey
    (1, "warn"),     #  75% → skip==0 → warn
    (2, "danger"),   #  25% → attend  → danger
])
def test_attendance_tag_tiers(saved, index, want):
    app, gk, _res = saved
    c = app.db()
    codes = [r[0] for r in c.execute(
        "SELECT DISTINCT subject_code FROM timetable_slots "
        "WHERE subject_code!='' ORDER BY subject_code")]
    c.close()
    assert len(codes) >= 3, str(codes[:5])
    att3 = app._attendance_index([app._course_view(c) for c in [
        {"code": codes[0], "description": "", "attended": 40, "max_hours": 40},
        {"code": codes[1], "description": "", "attended": 3, "max_hours": 4},
        {"code": codes[2], "description": "", "attended": 1, "max_hours": 4},
    ]])
    html_r = app.timetable_html(gk, attendance=att3)
    rows = html_r.split('<div class="tt-row')[1:]
    assert _tier_for(rows, codes[index]) == want, _tier_for(rows, codes[index])


def test_live_class_marker(saved, monkeypatch):
    app, gk, _res = saved

    class _FixedDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 14, 10, 5)  # Wed 10:05 → inside period 1 (09:30–10:20)

    monkeypatch.setattr(app, "datetime", _FixedDT)
    html_now = app.timetable_html(gk, attendance={})
    # the "Now" badge was retired with the redesign: the live class is marked by
    # the row modifier + the hero saying "Now · ends HH:MM" (no badge, no dot —
    # review R2)
    assert "tt-row--now" in html_now
    assert "now &middot; ends" in html_now


def test_soon_badge_retired(saved):
    app, gk, _res = saved
    html_now = app.timetable_html(gk, attendance={})
    assert "Soon" not in html_now and "tt-badge--soon" not in html_now


# ── room chip renders (the stock seed carries NO locations, so this branch was
#    never exercised): a room shows as a chip, a long one stays whole, and a
#    slot with no room renders no chip rather than an empty pill ──
@pytest.fixture
def rooms(saved):
    app, gk, _res = saved
    long = "Computer Lab-3 (Block C, 2nd Floor)"
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    c.execute("UPDATE timetable_slots SET location=? "
              "WHERE group_id=? AND day='Monday' AND period=1", (long, gid))
    c.execute("UPDATE timetable_slots SET location='' "
              "WHERE group_id=? AND day='Monday' AND period=2", (gid,))
    c.commit()
    c.close()
    return app, gk, long, app.timetable_html(gk)


def test_room_chip_rendered(rooms):
    _app, _gk, _long, html = rooms
    assert 'class=tt-chip' in html


def test_long_room_name_emitted_whole(rooms):
    _app, _gk, long, html = rooms
    assert long in html, long


def test_no_room_no_empty_chip(rooms):
    _app, _gk, _long, html = rooms
    assert 'class=tt-chip></span>' not in html


# location carry (same rule as the editor path): unchanged code keeps the
# room, swapped subject drops it (review #3)
def test_room_carry_on_resync(saved, parsed):
    app, gk, res = saved
    c = app.db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    c.execute("UPDATE timetable_slots SET location='Room 101' "
              "WHERE group_id=? AND day='Monday' AND period=1", (gid,))
    c.commit()
    c.close()
    app._save_timetable_group("tt0001", res)   # same codes -> room survives
    c = app.db()
    loc_same = c.execute("SELECT location FROM timetable_slots WHERE group_id=? "
                         "AND day='Monday' AND period=1", (gid,)).fetchone()[0]
    c.execute("UPDATE timetable_slots SET location='Room 101' "
              "WHERE group_id=? AND day='Monday' AND period=1", (gid,))
    c.commit()
    c.close()
    tt_swap = {**parsed, "grid": {**parsed["grid"],
                                  "Monday": {**parsed["grid"]["Monday"], 1: "99ZZZ99T"}}}
    app._save_timetable_group("tt0001", {**res, "timetable": tt_swap})  # swapped code -> room dropped
    c = app.db()
    loc_swap = c.execute("SELECT location FROM timetable_slots WHERE group_id=? "
                         "AND day='Monday' AND period=1", (gid,)).fetchone()[0]
    c.close()
    assert loc_same == "Room 101", str(loc_same)
    assert loc_swap == "", str(loc_swap)