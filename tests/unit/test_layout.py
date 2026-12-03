"""Card/widget engine contracts (v1.16.0): LAYOUT registry spans + widget ids,
WIDGETS partials exist, `when` filtering drops all-empty cards (no orphan
shell), unknown widget ids render NOTHING and never 500, widget derivations
(budget rows risk-first, teacher initials/mode, ticker states), and the
dashboard stylesheet block the partials depend on. Red-proof: breaks if the
grid, the guards or the derivations drift.
"""
import json
import time
from datetime import datetime as _dt
from datetime import timedelta as _td
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent

PERSONAL = {"Program": "B.Tech", "Batch": "2025", "Semester": "III SEMESTER",
            "Section": "A", "Student Name": "Test Student"}
MARKS = [{"code": "21CSC201J", "title": "DATA STRUCTURES",
          "components": [{"name": "FT-I", "entered": "04/Sep/2026",
                          "scored": 17.5, "max": 20.0}],
          "scored_total": 17.5, "max_total": 20.0}]
FACULTY = {"DATA STRUCTURES AND ALGORITHMS": {
    "subject_id": "90001",
    "staff": [["50001", "Dr. Test Alpha-Theory"],
              ["50002", "Dr. Beta Gamma-Practical"]]},
    "PROFESSIONAL ETHICS": {
        "subject_id": "90002",
        # portal writes no space after Dr. — widget must normalise for display
        "staff": [["50003", "Dr.Solo Faculty-Theory"]]}}
COURSES = [
    # comfortable (skip 2), at-limit (skip 0), below-line (attend 3), dropped
    {"code": "21CSC201J", "description": "DATA STRUCTURES AND ALGORITHMS",
     "attended": 10, "max_hours": 10},
    {"code": "21LEM201T", "description": "PROFESSIONAL ETHICS",
     "attended": 9, "max_hours": 12},
    {"code": "21CSC202J", "description": "DISCRETE STRUCTURES",
     "attended": 3, "max_hours": 5},
    {"code": "21CSC999X", "description": "EMPTY ROW",
     "attended": 0, "max_hours": 0},
]


@pytest.fixture
def seeded(app):
    """Profile + marks + faculty (incl. a Practical) + attendance + timetable."""
    c = app.db()
    c.execute("DELETE FROM component_tags")
    c.execute("""INSERT OR REPLACE INTO users(netid, password, personal_details_json,
                 marks_json, attendance_json, faculty_map_json, last_fetch)
                 VALUES('zz9999','x',?,?,?,?,?)""",
              (json.dumps(PERSONAL), json.dumps(MARKS),
               json.dumps({"courses": COURSES, "monthly": [], "period": None,
                           "daily_absent": {}}),
               json.dumps(FACULTY), int(time.time())))
    # timetable: 3 class slots on EVERY weekday (any-day ticker runs)
    gk = app._group_key(PERSONAL)
    c.execute("""INSERT OR IGNORE INTO timetable_groups(group_key, program, batch,
                 semester, section) VALUES(?, 'CSE CC', 2025, 3, 'A')""", (gk,))
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"):
        # periods 1..3 = class slots (period 0 is the break marker in SLOTS)
        for p, code in ((1, "21CSC201J"), (2, "21CSC202J"), (3, "21LEM201T")):
            c.execute("""INSERT OR IGNORE INTO timetable_slots(group_id, day, period,
                         subject_code, subject_name, location)
                         VALUES(?,?,?,?,?,?)""", (gid, d, p, code, "Test Subject", "R1"))
    c.commit()
    c.close()
    return app, gk


@pytest.fixture
def client(seeded):
    app, gk = seeded
    token = app.make_session_token("zz9999")

    def get(path="/"):
        cl = app.app.test_client()
        cl.set_cookie("srm_session", token)
        return cl.get(path)

    return app, gk, get


# ── 1. registry coherence ──────────────────────────────────────────────────
def test_layout_spans_exact(app):
    expect_layout = [("day", 4, 2), ("assess", 8, None), ("people", 8, None)]
    got = [(c_["id"], c_["span"], c_.get("row_span")) for c_ in app.LAYOUT]
    assert got == expect_layout, str(got)


def test_every_layout_widget_registered(app):
    ids = [w for c_ in app.LAYOUT for w in c_["widgets"]]
    assert all(w in app.WIDGETS for w in ids), \
        str([w for w in ids if w not in app.WIDGETS])


def test_every_widget_partial_exists(app):
    assert all((REPO / "app" / "templates" / v["partial"]).is_file()
               for v in app.WIDGETS.values())


def test_min_width_contract(app):
    assert all(v["min_w"] >= 250 for v in app.WIDGETS.values()), str(app.WIDGETS)


def test_assess_people_have_when_guards(app):
    assert "when" in app.LAYOUT[1] and "when" in app.LAYOUT[2]


# ── 2. derivations ─────────────────────────────────────────────────────────
def test_budget_rows_risk_first(app):
    views = [app._course_view(x) for x in COURSES]
    rows = app._budget_rows(views)
    assert rows == [("Data Structures And Algorithms", "+3", 2),
                    ("Professional Ethics", "0", 1),
                    ("Discrete Structures", "-3", 0)], str(rows)


@pytest.fixture
def teachers(app):
    return app._teacher_groups(app._faculty_view(FACULTY, []))


def test_teacher_initials_and_mode(teachers):
    staff0 = {s["name"]: s for s in teachers[0]["staff"]}
    assert staff0["Dr. Test Alpha"]["ini"] == "TA" \
        and staff0["Dr. Test Alpha"]["mode"] == "Theory" \
        and staff0["Dr. Beta Gamma"]["ini"] == "BG" \
        and staff0["Dr. Beta Gamma"]["mode"] == "Practical", str(teachers)


def test_honorific_spacing_normalised(teachers):
    solo = [g for g in teachers if g["name"] == "Professional Ethics"][0]["staff"][0]
    assert solo["name"] == "Dr. Solo Faculty", str(solo)


# ticker states via a fake clock (seed has 3 classes every weekday)
class FakeDT:
    @staticmethod
    def now():
        return FakeDT._t


@pytest.fixture
def ticker(seeded, monkeypatch):
    app, gk = seeded
    own = {1, 2, 3}
    first_start = next(s["start"] for s in app.SLOTS
                       if s["type"] == "class" and s["period"] in own)
    last_end = [s for s in app.SLOTS
                if s["type"] == "class" and s["period"] in own][-1]["end"]

    def at(day, hhmm):
        FakeDT._t = _dt.strptime(f"2026-10-12 {hhmm}", "%Y-%m-%d %H:%M")
        # 2026-10-12 is a Monday; strftime('%A') from FakeDT.now drives the day
        monkeypatch.setattr(app, "datetime",
                            type("M", (), {"now": staticmethod(lambda: FakeDT._t)}))
        return app._today_ticker(gk)

    mid_first = _dt.strptime(first_start, "%H:%M") + _td(minutes=10)
    done_t = _dt.strptime(last_end, "%H:%M") + _td(minutes=5)
    return app, gk, at, mid_first.strftime("%H:%M"), done_t.strftime("%H:%M")


def test_ticker_in_class(ticker):
    _app, _gk, at, mid_first, _done = ticker
    t1 = at("Monday", mid_first)
    assert t1 and t1["state"] == "now" and t1["prev"] is None \
        and t1["now"]["code"] == "21CSC201J" and t1["next"]["code"] == "21CSC202J", str(t1)


def test_ticker_day_done(ticker):
    _app, _gk, at, _mid_first, done_t = ticker
    t2 = at("Monday", done_t)
    assert t2 and t2["state"] == "done" and t2["now"] is None \
        and t2["prev"]["code"] == "21LEM201T", str(t2)


def test_ticker_weekend_no_timetable_day(seeded, monkeypatch):
    app, gk = seeded
    FakeDT._t = _dt(2026, 10, 18, 10, 0)  # Sunday: no timetable day
    monkeypatch.setattr(app, "datetime",
                        type("M", (), {"now": staticmethod(lambda: FakeDT._t)}))
    assert app._today_ticker(gk) is None


# ── 3. HTTP renders ────────────────────────────────────────────────────────
def test_dashboard_layout_renders(client):
    _app, _gk, get = client
    r = get()
    html = r.get_data(as_text=True)
    assert r.status_code == 200, str(r.status_code)
    assert 'lg:grid-cols-12' in html
    assert 'lg:col-span-4' in html and 'lg:row-span-2' in html
    assert html.count('lg:col-span-8') == 2, str(html.count('lg:col-span-8'))
    assert 'Internal marks' in html and '17.5/20' in html


def test_attendance_margin_classes_on_attendance_route(client):
    _app, _gk, get = client
    # P3.1: the budget rows/alert classes render on /attendance now, not on "/";
    # the layout assertions above stay on "/" because the cards live there.
    # 'attend N' is rendered by the timetable grid, which now lives on /timetable.
    att = get("/attendance").get_data(as_text=True)
    assert 'att-neg' in att and 'can skip' not in att, \
        "neg=%s skip=%s" % ('att-neg' in att, 'can skip' in att)


def test_attend_n_on_timetable_route(client):
    _app, _gk, get = client
    tt = get("/timetable").get_data(as_text=True)
    assert 'attend 3' in tt, "'attend 3' %s /timetable" % (
        'in' if 'attend 3' in tt else 'MISSING from')


def test_people_card_two_up(client):
    _app, _gk, get = client
    html = get().get_data(as_text=True)
    assert 'sm:grid-cols-2' in html, "cols wrapper missing"
    assert 'From the mid-sem feedback form' in html and 'Practical' in html \
        and 'Dr. Beta Gamma' in html


def test_notices_widget_gone(client):
    _app, _gk, get = client
    html = get().get_data(as_text=True)
    assert 'Notices' not in html, "a release-notes feed reappeared on the dashboard"


def test_stylesheet_block_present(client):
    _app, _gk, get = client
    html = get().get_data(as_text=True)
    assert all(k in html for k in ('.wlabel{', '.wbox{', '.att-neg{'))


def test_institute_email_no_gmail(client):
    _app, _gk, get = client
    html = get().get_data(as_text=True)
    assert "zz9999@srmist.edu.in" in html


def test_unknown_widget_id_renders_nothing(client, monkeypatch):
    app, _gk, get = client
    monkeypatch.setattr(app, "LAYOUT",
                        app.LAYOUT + [{"id": "bogus-card", "span": 4, "widgets": ["nope"]}])
    r2 = get()
    h2 = r2.get_data(as_text=True)
    assert r2.status_code == 200 and 'nope' not in h2, f"{r2.status_code}"


@pytest.fixture
def empty_cards(client):
    """All-empty cards dropped: strip marks+faculty+attendance -> only day card."""
    app, gk, get = client
    c = app.db()
    c.execute("""UPDATE users SET marks_json='[]', faculty_map_json='{}',
                 attendance_json=? WHERE netid='zz9999'""",
              (json.dumps({"courses": [], "monthly": [], "period": None,
                           "daily_absent": {}}),))
    c.commit()
    c.close()
    # The seed has classes Mon-Fri only, and both widgets this checks are
    # weekday-driven (today.html hides itself on an empty day by design). Pin
    # the clock to a weekday or the assertion only passes Tue-Fri and fails
    # every weekend — which is exactly how this stayed "known pre-existing".
    return app, gk, get


def test_all_empty_cards_hidden(empty_cards, monkeypatch):
    app, _gk, get = empty_cards
    monkeypatch.setattr(app, "datetime", type("M", (), {"now": staticmethod(
        lambda: _dt(2026, 10, 12, 9, 45))}))  # Monday 09:45
    h3 = get().get_data(as_text=True)
    assert 'lg:col-span-4' in h3 and 'lg:col-span-8' not in h3
    # The ticker widget hides itself on a weekend / a day with no timetable slots
    # ("ticker weekend/no-timetable day -> None" above), so 'Today' is only in the
    # markup on a school day. The card's own weekend line is 'Done for today'.
    # Asserting bare 'Today' made this suite red every Saturday and Sunday - it
    # blocked PR #162's unit job on a Sunday and every auto-bump PR since.
    assert 'This week' in h3 and ('Today' in h3 or 'Done for today' in h3), h3[:400]