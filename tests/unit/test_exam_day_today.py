"""One runnable check: an exam day replaces the class ticker and the timetable hero.

Both surfaces read ONE helper — _exam_today() in app/views/ticker.py — so this
file pins that helper plus both render paths against a pinned clock. Red-proof:
the same page WITHOUT today's exam rows must keep the class hero ("starts"),
and an exam dated tomorrow must not hijack today. Both are asserted below.

Run: DATA_DIR=$(mktemp -d) .venv/bin/python tests/unit/test_exam_day_today.py
"""
import os
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="osrm-exam-day-"))

import app.app as A  # noqa: E402  (DATA_DIR first)

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if not ok else ""))


# -- seed: one timetable group, periods 1-3 every weekday (same as test_layout)
PERSONAL = {"Program": "B.Tech", "Batch": "2025", "Semester": "III SEMESTER",
            "Section": "A", "Student Name": "Test Student"}
gk = A._group_key(PERSONAL)
c = A.db()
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


class _FixedDT(datetime):
    """Wednesday 10:05 — inside period 1 of the corrected grid."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 14, 10, 5)


EXAM = {"code": "21MAB206T", "name": "NUMERICAL METHODS AND ANALYSIS",
        "date": "14-10-2026", "session": "AN", "slot": "02:00-05:00",
        "hall": "219", "seat": "6"}


def hero_of(html):
    """The hero's title+subline only — the class rows below must not score."""
    if 'tt-hero-txt"' not in html:
        return ""
    return html.split('tt-hero-txt"', 1)[1].split('<span class="tt-hero-day"', 1)[0]


real_dt = A.datetime
A.datetime = _FixedDT
try:
    exams_today = A._exams_view([dict(EXAM)])
    exams_tomorrow = A._exams_view([dict(EXAM, date="15-10-2026")])
    exams_two = A._exams_view([dict(EXAM), dict(EXAM, code="21CSC201J", session="FN",
                                               name="DATA STRUCTURES", slot="09:30-12:30")])
    ticker = A._today_ticker(gk, exams_today)
    ticker_off = A._today_ticker(gk)                       # control: class day
    page = A.timetable_html(gk, exams=exams_today)
    page_off = A.timetable_html(gk)                        # control: class hero
    page_tomorrow = A.timetable_html(gk, exams=exams_tomorrow)
    page_two = A.timetable_html(gk, exams=exams_two)
    today_rows = A._exam_today(exams_today)
    tomorrow_rows = A._exam_today(exams_tomorrow)
    widget = A.app.jinja_env.get_template("partials/widgets/today.html").render(
        ticker=ticker, dash={"week": {"today_absent": False}})
finally:
    A.datetime = real_dt

# -- 1. one helper decides "is today an exam day" ----------------------------
check("_exam_today picks today's row", [r["hall"] for r in today_rows] == ["219"],
      str(today_rows))
check("_exam_today ignores a tomorrow exam", tomorrow_rows == [], str(tomorrow_rows))
check("_exam_today on junk/None is []", A._exam_today(None) == []
      and A._exam_today({"rows": [{"date": "junk"}]}) == [])

# -- 2. dashboard ticker: exam state, never a class row ----------------------
check("ticker on exam day: state=exam + rows", ticker and ticker["state"] == "exam"
      and len(ticker["exam"]) == 1, str(ticker))
check("ticker on exam day carries no class row",
      ticker and ticker["now"] is None and ticker["next"] is None and ticker["prev"] is None)
check("ticker control (no exams) keeps the class state",
      ticker_off and ticker_off["state"] == "now" and ticker_off["now"]["code"] == "21CSC201J",
      str(ticker_off))

# -- 3. the SSR widget paints exam metadata, not the class ticker ------------
check("today.html paints the exam name", "Numerical Methods And Analysis" in widget, widget[:600])
check("today.html paints the clock slot start", "02:00" in widget)
check("today.html paints hall + seat", "Hall 219" in widget and "Seat 6" in widget)
check("today.html drops the class ticker", "All done for today" not in widget
      and "21CSC201J" not in widget)
check("today.html marks the widget as Exam", "Exam</span>" in widget)

# -- 4. timetable hero swaps for the exam, controls keep the class hero ------
hero = hero_of(page)
check("hero: exam name is the title", "Numerical Methods And Analysis" in hero, hero)
check("hero: code + session + clock slot", "21MAB206T" in hero and "AN" in hero
      and "02:00-05:00" in hero, hero)
check("hero: hall + seat", "Hall 219" in hero and "Seat 6" in hero, hero)
check("hero: no countdown on an exam day",
      "starts" not in hero and "ends" not in hero and "next class" not in hero, hero)
# control at 10:05 is the LIVE class, so its hero says "now · ends" — the point
# is that the class hero still paints whenever today has no exam row.
control = hero_of(page_off)
check("hero control (no exams): the class hero stays",
      "21CSC201J" in control and "ends" in control, control)
check("hero control: tomorrow's exam does not hijack today",
      "21CSC201J" in hero_of(page_tomorrow) and "Hall 219" not in page_tomorrow,
      hero_of(page_tomorrow))

# -- 5. two papers in one day both keep their metadata -----------------------
hero2 = hero_of(page_two)
check("two exams: 'Exams today' title, both codes and halls",
      "Exams today" in hero2 and "21MAB206T" in hero2 and "21CSC201J" in hero2
      and "Hall 219" in hero2, hero2)

# -- 6. portal text is escaped at the hero (it is untrusted input) -----------
class _EscDT(_FixedDT):
    pass


A.datetime = _FixedDT
try:
    evil = A._exams_view([dict(EXAM, hall="<b>219", seat="6&7")])
    evil_hero = hero_of(A.timetable_html(gk, exams=evil))
finally:
    A.datetime = real_dt
check("hero escapes portal hall/seat", "<b>219" not in evil_hero and "&lt;b&gt;219" in evil_hero
      and "6&amp;7" in evil_hero, evil_hero)

fails = [n for n, ok in results if not ok]
print(f"\n{len(results)-len(fails)}/{len(results)} PASS" + (f" | FAILED: {fails}" if fails else ""))
sys.exit(1 if fails else 0)
