"""One runnable check: an exam day replaces the class ticker and the timetable hero.

Both surfaces read ONE helper — _exam_today() in app/views/ticker.py — so this
file pins that helper plus both render paths against a pinned clock. Red-proof:
the same page WITHOUT today's exam rows must keep the class hero ("starts"),
and an exam dated tomorrow must not hijack today. Both are asserted below.

Self-contained: temp DATA_DIR, seeded timetable group, no server/network.
"""
from datetime import datetime

import pytest

PERSONAL = {"Program": "B.Tech", "Batch": "2025", "Semester": "III SEMESTER",
            "Section": "A", "Student Name": "Test Student"}
EXAM = {"code": "21MAB206T", "name": "NUMERICAL METHODS AND ANALYSIS",
        "date": "14-10-2026", "session": "AN", "slot": "02:00-05:00",
        "hall": "219", "seat": "6"}


class _FixedDT(datetime):
    """Wednesday 10:05 — inside period 1 of the corrected grid."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 14, 10, 5)


@pytest.fixture
def exam_day(app, monkeypatch):
    """Seed one timetable group (periods 1-3 every weekday) and pin the clock."""
    gk = app._group_key(PERSONAL)
    c = app.db()
    c.execute("""INSERT OR IGNORE INTO timetable_groups(group_key, program, batch,
                 semester, section) VALUES(?, 'CSE CC', 2025, 3, 'A')""", (gk,))
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"):
        for p, code in ((1, "21CSC201J"), (2, "21CSC202J"), (3, "21LEM201T")):
            c.execute("""INSERT OR IGNORE INTO timetable_slots(group_id, day, period,
                         subject_code, subject_name, location) VALUES(?,?,?,?,?,?)""",
                      (gid, d, p, code, "TEST SUBJECT", "R1"))
    c.commit()
    c.close()
    monkeypatch.setattr(app, "datetime", _FixedDT)
    return app, gk


def hero_of(html):
    """The hero's title+subline only — the class rows below must not score."""
    if 'tt-hero-txt"' not in html:
        return ""
    return html.split('tt-hero-txt"', 1)[1].split('<span class="tt-hero-day"', 1)[0]


@pytest.fixture
def rendered(exam_day):
    app, gk = exam_day
    exams_today = app._exams_view([dict(EXAM)])
    exams_tomorrow = app._exams_view([dict(EXAM, date="15-10-2026")])
    exams_two = app._exams_view([dict(EXAM), dict(EXAM, code="21CSC201J", session="FN",
                                                  name="DATA STRUCTURES", slot="09:30-12:30")])
    ticker = app._today_ticker(gk, exams_today)
    ticker_off = app._today_ticker(gk)                       # control: class day
    page = app.timetable_html(gk, exams=exams_today)
    page_off = app.timetable_html(gk)                        # control: class hero
    page_tomorrow = app.timetable_html(gk, exams=exams_tomorrow)
    page_two = app.timetable_html(gk, exams=exams_two)
    widget = app.app.jinja_env.get_template("partials/widgets/today.html").render(
        ticker=ticker, dash={"week": {"today_absent": False}})
    return app, {
        "today": exams_today, "tomorrow": exams_tomorrow, "two": exams_two,
        "ticker": ticker, "ticker_off": ticker_off, "page": page,
        "page_off": page_off, "page_tomorrow": page_tomorrow,
        "page_two": page_two, "widget": widget,
    }


# -- 1. one helper decides "is today an exam day" ----------------------------
def test_exam_today_picks_todays_row(rendered):
    app, r = rendered
    assert [row["hall"] for row in app._exam_today(r["today"])] == ["219"]


def test_exam_today_ignores_tomorrow(rendered):
    app, r = rendered
    assert app._exam_today(r["tomorrow"]) == []


@pytest.mark.parametrize("rows", [
    None,
    {"rows": [{"date": "junk"}]},
], ids=["None", "junk rows"])
def test_exam_today_junk_is_empty(rendered, rows):
    app, _r = rendered
    assert app._exam_today(rows) == []


# -- 2. dashboard ticker: exam state, never a class row ----------------------
def test_ticker_exam_day_state_and_rows(rendered):
    _app, r = rendered
    ticker = r["ticker"]
    assert ticker and ticker["state"] == "exam" and len(ticker["exam"]) == 1, str(ticker)


def test_ticker_exam_day_carries_no_class_row(rendered):
    _app, r = rendered
    ticker = r["ticker"]
    assert ticker and ticker["now"] is None and ticker["next"] is None \
        and ticker["prev"] is None


def test_ticker_control_keeps_class_state(rendered):
    _app, r = rendered
    ticker = r["ticker_off"]
    assert ticker and ticker["state"] == "now" \
        and ticker["now"]["code"] == "21CSC201J", str(ticker)


# -- 3. the SSR widget paints exam metadata, not the class ticker ------------
def test_widget_paints_exam_name(rendered):
    _app, r = rendered
    assert "Numerical Methods And Analysis" in r["widget"], r["widget"][:600]


def test_widget_paints_clock_slot_start(rendered):
    _app, r = rendered
    assert "02:00" in r["widget"]


def test_widget_paints_hall_and_seat(rendered):
    _app, r = rendered
    assert "Hall 219" in r["widget"] and "Seat 6" in r["widget"]


def test_widget_drops_class_ticker(rendered):
    _app, r = rendered
    assert "All done for today" not in r["widget"] and "21CSC201J" not in r["widget"]


def test_widget_marks_exam(rendered):
    _app, r = rendered
    assert "Exam</span>" in r["widget"]


# -- 4. timetable hero swaps for the exam, controls keep the class hero ------
def test_hero_exam_name_is_title(rendered):
    _app, r = rendered
    hero = hero_of(r["page"])
    assert "Numerical Methods And Analysis" in hero, hero


def test_hero_code_session_clock_slot(rendered):
    _app, r = rendered
    hero = hero_of(r["page"])
    assert "21MAB206T" in hero and "AN" in hero and "02:00-05:00" in hero, hero


def test_hero_hall_and_seat(rendered):
    _app, r = rendered
    hero = hero_of(r["page"])
    assert "Hall 219" in hero and "Seat 6" in hero, hero


def test_hero_no_countdown_on_exam_day(rendered):
    _app, r = rendered
    hero = hero_of(r["page"])
    assert "starts" not in hero and "ends" not in hero and "next class" not in hero, hero


def test_hero_control_class_hero_stays(rendered):
    # control at 10:05 is the LIVE class, so its hero says "now · ends" — the
    # point is that the class hero still paints whenever today has no exam row.
    _app, r = rendered
    control = hero_of(r["page_off"])
    assert "21CSC201J" in control and "ends" in control, control


def test_hero_tomorrow_exam_does_not_hijack_today(rendered):
    _app, r = rendered
    hero = hero_of(r["page_tomorrow"])
    assert "21CSC201J" in hero and "Hall 219" not in r["page_tomorrow"], hero


# -- 5. two papers in one day both keep their metadata -----------------------
def test_two_exams_keep_metadata(rendered):
    _app, r = rendered
    hero = hero_of(r["page_two"])
    assert "Exams today" in hero and "21MAB206T" in hero and "21CSC201J" in hero \
        and "Hall 219" in hero, hero


# -- 6. portal text is escaped at the hero (it is untrusted input) -----------
def test_hero_escapes_portal_hall_seat(exam_day):
    app, gk = exam_day
    evil = app._exams_view([dict(EXAM, hall="<b>219", seat="6&7")])
    evil_hero = hero_of(app.timetable_html(gk, exams=evil))
    assert "<b>219" not in evil_hero and "&lt;b&gt;219" in evil_hero \
        and "6&amp;7" in evil_hero, evil_hero