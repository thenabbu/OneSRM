"""Attendance view model — frozen-table unit suite (spec §6.1).

TODAY is INJECTED as 2026-10-05 (never date.today()) so every number is
deterministic. Covers the meter-row fields (_course_view), the semester
budgets (_attendance_budgets), the spec §4 timetable join, degrade cases
(no exams → --, w=0 → hidden, C=0 → --, period absent → annotation
dropped) and the absences card (date · hours only). Offline: no server.
"""
import json
from datetime import date
from types import SimpleNamespace

import pytest

from app.views import attendance as _attendance
from app.views import timetable as _timetable

TODAY = date(2026, 10, 5)                     # frozen clock [F2]
PERIOD = {"from": "20/Jul/2026", "to": "25/Sep/2026"}
EXAMS = [{"code": "21CSC201J", "name": "Data Structures", "date": "24-12-2026", "session": "AN"}]
# spec §6.1 frozen table: name, A, C, w, pct(1dp, truncated), t75, (+skip/−attend), M90, M_end
_T75 = 38
TABLE = [
    ("DBMS",           31,  50, 4, "62.0", _T75, ("skip", 0),  ("attend", 26), 0,  5),
    ("Networks",       34,  50, 3, "68.0", _T75, ("skip", 0),  ("attend", 14), 0,  5),
    ("Electronics",    37,  50, 3, "74.0", _T75, ("skip", 0),  ("attend", 2),  0,  8),
    ("Discrete Maths", 38,  50, 3, "76.0", _T75, ("skip", 0),  None,           1,  9),
    ("OOP",            41,  50, 3, "82.0", _T75, ("skip", 4),  None,           4,  12),
    ("DBMS Lab",       44,  50, 3, "88.0", _T75, ("skip", 8),  None,           7,  15),
    ("Data Structures", 91, 100, 6, "91.0", 75,   ("skip", 21), None,           18, 33),
]


@pytest.fixture
def av():
    # The view model spans two modules; the tests address names, not modules.
    merged = {}
    for mod in (_attendance, _timetable):
        merged.update({k: v for k, v in vars(mod).items() if not k.startswith("__")})
    return SimpleNamespace(**merged)


def _view(av, name, attended, max_hours):
    return av._course_view({
        "attended": attended, "max_hours": max_hours,
        "absent": max_hours - attended,
        "code": name[:4].replace(" ", ""), "description": name,
    })


# 1) _bunk_line semantics preserved through the _bunk_counts refactor [F10]
@pytest.mark.parametrize("attended,total,want", [
    (34, 40, "Can miss 5 more classes and stay above 75%"),
    (24, 36, "Attend the next 12 classes in a row to reach 75%"),
    (38, 50, "One more miss drops you below 75%"),
    (0, 0, None),
], ids=["34/40 can-miss-5", "24/36 attend-12", "38/50 one-more-miss", "C=0 None"])
def test_bunk_line_semantics(av, attended, total, want):
    assert av._bunk_line(attended, total) == want


def test_bunk_counts_total_zero_both_none(av):
    assert av._bunk_counts(0, 0) == (None, None)


# 2) frozen table: pct 0dp, t75, now-budgets, M90, M_end
def test_exam_stop_first_exam_minus_one(av):
    assert av._exam_stop(EXAMS) == date(2026, 12, 23)


def test_weekdays_after_today_to_stop(av):
    assert av._weekdays(date(2026, 10, 6), date(2026, 12, 23)) == 57


def test_weekdays_period_start_to_today_inclusive(av):
    assert av._weekdays(date(2026, 7, 20), TODAY) == 56


@pytest.mark.parametrize(
    "name,attended,max_hours,load,pct,t75,skip,attend,m90,m_end", TABLE,
    ids=[r[0] for r in TABLE],
)
def test_frozen_course_row(av, name, attended, max_hours, load, pct, t75, skip, attend, m90, m_end):
    cv = _view(av, name, attended, max_hours)
    b = av._attendance_budgets(attended, max_hours, load, PERIOD, EXAMS, TODAY)
    assert cv["pct_disp"] == pct, str(cv["pct_disp"])
    assert cv["t75"] == t75, str(cv["t75"])
    if attend is not None:
        assert cv["skip_now"] is None and cv["attend_now"] == attend[1], \
            f"skip={cv['skip_now']} attend={cv['attend_now']}"
    else:
        assert cv["skip_now"] == skip[1] and cv["attend_now"] is None, \
            f"skip={cv['skip_now']} attend={cv['attend_now']}"
    assert b["m90"] == m90, str(b["m90"])
    assert b["m_end"] == m_end, str(b["m_end"])
    assert abs(cv["fill"] - 100.0 * attended / max_hours) < 1e-9, str(cv["fill"])


def test_days_left_90(av):
    b = av._attendance_budgets(31, 50, 4, PERIOD, EXAMS, TODAY)
    assert b["days_left_90"] == 34, str(b["days_left_90"])


def test_days_left_exam(av):
    b = av._attendance_budgets(31, 50, 4, PERIOD, EXAMS, TODAY)
    assert b["days_left_exam"] == 79, str(b["days_left_exam"])


# 3) orange rule: pct ≥ 75 AND skip_now == 0 → warn tint (Discrete Maths)
def test_orange_rule_warn_tint(av):
    cv = _view(av, "Discrete Maths", 38, 50)
    assert cv["tint"] == "warn", cv["tint"]


def test_below_75_red_tint(av):
    cv = av._course_view({"attended": 31, "max_hours": 50, "absent": 19,
                          "code": "B", "description": "DBMS"})
    assert cv["tint"] == "red"


def test_comfortable_gray_tint(av):
    cv = av._course_view({"attended": 91, "max_hours": 100, "absent": 9,
                          "code": "S", "description": "DS"})
    assert cv["tint"] == "gray"


# 4) negative clamp: budgets never go below 0
def test_negative_clamp_m90(av):
    b = av._attendance_budgets(0, 100, 5, None, EXAMS, TODAY)
    assert b["m90"] >= 0, str(b["m90"])


def test_negative_clamp_m_end(av):
    b = av._attendance_budgets(0, 100, 5, PERIOD, EXAMS, TODAY)
    assert b["m_end"] >= 0, str(b["m_end"])


# 5) degrade cases [F9]
def test_no_exams_m_end_none(av):
    nb = av._attendance_budgets(31, 50, 4, PERIOD, [], TODAY)
    assert nb["m_end"] is None and nb["days_left_exam"] is None


def test_no_exams_m90_still_computed(av):
    nb = av._attendance_budgets(31, 50, 4, PERIOD, [], TODAY)
    assert nb["m90"] == 0


def test_zero_weekly_load_hides_budgets(av):
    z = av._attendance_budgets(31, 50, 0, PERIOD, EXAMS, TODAY)
    assert z["m90"] is None and z["m_end"] is None


def test_zero_max_hours_pct_and_fill_none(av):
    c0 = av._course_view({"attended": 0, "max_hours": 0, "absent": 0,
                          "code": "Z", "description": "Zero"})
    assert c0["pct_disp"] is None and c0["fill"] is None


# 1dp TRUNCATION, not rounding: SRM detains below 75, so a figure that ROUNDS to
# 75 must still read as what it is. 1223/1631 = 74.9847% used to print "75".
@pytest.mark.parametrize("attended,max_hours,want", [
    (1223, 1631, "74.9"), (7499, 10000, "74.9"), (2249, 3000, "74.9"),
    (2, 3, "66.6"), (73, 100, "73.0"), (3, 4, "75.0"),
    (1, 1, "100.0"), (0, 50, "0.0"),
], ids=lambda v: str(v))
def test_pct_truncation(av, attended, max_hours, want):
    got = av._course_view({"attended": attended, "max_hours": max_hours,
                           "absent": max_hours - attended,
                           "code": "T", "description": "T"})["pct_disp"]
    assert got == want, str(got)


def test_truncated_74_9_stays_below_75_line(av):
    cv = av._course_view({"attended": 1223, "max_hours": 1631, "absent": 408,
                          "code": "T", "description": "T"})
    assert cv["tint"] == "red"


def test_truncated_74_9_bunk_line(av):
    # the MI line reads the same number: 74.9847% must say "attend 1", never
    # "can miss 0"
    cv = av._course_view({"attended": 1223, "max_hours": 1631, "absent": 408,
                          "code": "T", "description": "T"})
    assert cv["bunk_line"] == "Attend the next 1 class in a row to reach 75%"


def test_month_pct_disp_truncates_too(av):
    # monthly absences card: same truncation, same reason
    am = av._month_view({"month": "Oct / 2026", "present": 1223, "absent": 408,
                         "od_present": 0, "od_absent": 0, "ml": 0})
    assert am["pct_disp"] == "74.9", str(am["pct_disp"])


def test_zero_max_hours_no_pinned_numbers(av):
    c0 = av._course_view({"attended": 0, "max_hours": 0, "absent": 0,
                          "code": "Z", "description": "Zero"})
    assert c0["skip_now"] is None and c0["attend_now"] is None


def test_period_absent_days_left_90_dropped(av):
    pa = av._attendance_budgets(31, 50, 4, None, EXAMS, TODAY)
    assert pa["days_left_90"] is None


def test_period_absent_budgets_kept(av):
    pa = av._attendance_budgets(31, 50, 4, None, EXAMS, TODAY)
    assert pa["m90"] == 0 and pa["m_end"] == 5


def test_period_junk_days_left_90_dropped(av):
    pj = av._attendance_budgets(31, 50, 4, {"from": "junk", "to": "x"}, EXAMS, TODAY)
    assert pj["days_left_90"] is None


def test_junk_exam_dates_skipped(av):
    assert av._exam_stop([{"date": "junk"}, {"date": "24-12-2026"}]) == date(2026, 12, 23)


# 6) spec §4 join unit test [F9]
@pytest.fixture
def join_index(av):
    courses = [
        av._course_view({"attended": 38, "max_hours": 50, "absent": 12,
                         "code": "21X", "description": "DBMS"}),
        av._course_view({"attended": 91, "max_hours": 100, "absent": 9,
                         "code": "21Y", "description": "Data Structures"}),
    ]
    return courses, av._attendance_index(courses)


def test_custom_code_neutral_before_name_match(av, join_index):
    _courses, idx = join_index
    assert av._join_attendance(idx, {"21X"}, "21X", "DBMS") is None


def test_unmatched_neutral(av, join_index):
    _courses, idx = join_index
    assert av._join_attendance(idx, set(), "ZZZ", "Nothing") is None


def test_code_exact_matched(av, join_index):
    _courses, idx = join_index
    got = av._join_attendance(idx, set(), "21X", "whatever")
    assert (got or {}).get("code") == "21X"


def test_name_fallback_matched(av, join_index):
    _courses, idx = join_index
    got = av._join_attendance(idx, set(), "nope", "  dbms ")
    assert (got or {}).get("code") == "21X"


def test_unmatched_never_yields_numeric_zero(av, join_index):
    _courses, idx = join_index
    got = av._join_attendance(idx, set(), "ZZZ", "Nothing")
    assert got is None or got["pct_disp"] != 0


def test_empty_index_neutral(av):
    assert av._join_attendance(None, set(), "21X", "DBMS") is None


# 7) glance sig derives from the joined course (neutral for None)
def test_sig_danger_for_must_attend(av):
    course = av._course_view({"attended": 31, "max_hours": 50, "absent": 19,
                              "code": "21X", "description": "DBMS"})
    assert (av._tt_att_sig(course) or {}).get("cls") == "danger"


def test_sig_can_skip_ok(av, join_index):
    courses, _idx = join_index
    assert (av._tt_att_sig(courses[1]) or {}).get("text") == "can skip 21"


def test_sig_skip_zero_warn_no_margin(av):
    course = av._course_view({"attended": 38, "max_hours": 50, "absent": 12,
                              "code": "D", "description": "Discrete Maths"})
    assert (av._tt_att_sig(course) or {}).get("text") == "no margin"


def test_sig_neutral_for_no_join(av):
    assert av._tt_att_sig(None) is None


# 8) absences rows: date · hours ONLY (no subject column) [R5]
@pytest.fixture
def absences(av):
    return av._absences_view(json.loads(json.dumps(
        {"SEP / 2026": [{"date": "03-09-2026", "hours": "3"}]})))


def test_absences_grouped_by_month(absences):
    assert absences and absences[0]["label"] == "Sep 2026", str(absences)


def test_absences_row_keys_date_hours(absences):
    assert absences and all(set(r) == {"date", "hours"} for r in absences[0]["rows"]), str(absences)


def test_absences_date_rendered(absences):
    assert (absences and absences[0]["rows"][0]["date"] == "03 Sep"
            and absences[0]["rows"][0]["hours"] == "3"), str(absences)


def test_absences_empty(av):
    assert av._absences_view({}) == []


def test_absences_junk_date_shown_raw(av):
    rows = av._absences_view({"X": [{"date": "?", "hours": "1"}]})
    assert rows[0]["rows"][0]["date"] == "?"


@pytest.mark.parametrize("raw,want", [
    ("DATABASE MANAGEMENT SYSTEMS", "Database Management Systems"),
    ("CN Lab", "CN Lab"),
], ids=["ALL CAPS portal name", "mixed-case custom untouched"])
def test_title_case(av, raw, want):
    assert av._title_case(raw) == want


# 9) margin = the SAME signed _bunk_counts the dashboard widget shows — one sign
#    language, one threshold. +skip (incl. 0) / -attend / None (nothing held → `--`).
@pytest.mark.parametrize("attended,max_hours,want", [
    (41, 50, 4), (38, 50, 0), (31, 50, -26), (0, 0, None),
    (75, 100, 0), (74, 100, -4), (76, 100, 1), (3, 4, 0), (5, 5, 1),
], ids=lambda v: str(v))
def test_margin_matches_bunk_counts(av, attended, max_hours, want):
    cv = av._course_view({"attended": attended, "max_hours": max_hours,
                          "absent": max_hours - attended,
                          "code": "M", "description": "M"})
    assert cv["margin"] == want, str(cv["margin"])


@pytest.mark.parametrize("attended,max_hours", [
    (41, 50), (38, 50), (31, 50), (91, 100), (74, 100),
])
def test_table_margin_equals_widget(av, attended, max_hours):
    cv = av._course_view({"attended": attended, "max_hours": max_hours,
                          "absent": max_hours - attended,
                          "code": "M", "description": "M"})
    (_, widget, _risk), = av._budget_rows([cv])
    m = cv["margin"]
    expect = "0" if m == 0 else (f"+{m}" if m > 0 else f"{m}")
    assert widget == expect, f"table={m!r} widget={widget!r}"


@pytest.mark.parametrize("course", [
    {"attended": "x", "max_hours": "y", "description": "J"},
    {"description": "J"},
], ids=["junk attended", "None attended/max"])
def test_malformed_margin_no_crash(av, course):
    assert av._course_view(course).get("margin") is None