"""One runnable check for the internal-marks view model: formatting (dates,
maxima, scores), name-order sorting, IE-1 derivation + /50-/60 conversion,
confirmed-vs-derived override, the single accent, and the class-scoped key."""
from datetime import date as _date
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.portal.parsers import common as _common
from app.views import marks as _marks


@pytest.fixture
def mv(app):
    # The view model spans three modules; the tests address names, not modules.
    # dashboard is imported after the app fixture has resolved the module cycle.
    from app.views import dashboard as _dashboard

    merged = {}
    for mod in (_common, _marks, _dashboard):
        merged.update({k: v for k, v in vars(mod).items() if not k.startswith("__")})
    return SimpleNamespace(**merged)


FT = [{"name": f"FT-{n}", "entered": d, "scored": s, "max": m} for n, d, s, m in (
    ("I", "04/Sep/2026", 5.0, 5.0), ("II", "09/Sep/2026", 11.7, 15.0),
    ("III", "07/Oct/2026", 12.0, 15.0), ("IV", "19/Nov/2026", 8.5, 15.0))] + [
    {"name": "LLT-I", "entered": "02/Nov/2026", "scored": 8.0, "max": 10.0}]
PRAC = [{"name": "FP-I", "entered": "23/Sep/2026", "scored": 8.0, "max": 10.0},
        {"name": "FP-II", "entered": "16/Nov/2026", "scored": 5.7, "max": 10.0},
        {"name": "PBL-I", "entered": "09/Oct/2026", "scored": 20.0, "max": 20.0},
        {"name": "PBL-II", "entered": "16/Sep/2026", "scored": 20.0, "max": 20.0},
        {"name": "PBL-III", "entered": "26/Aug/2026", "scored": 20.0, "max": 20.0}]
MARKS = [
    {"code": "21CSS201T", "title": "COMPUTER ORGANIZATION AND ARCHITECTURE",
     "components": [{"name": "FT-I", "entered": "04/Sep/2026", "scored": 4.5, "max": 5.0},
                    {"name": "FT-II", "entered": "09/Sep/2026", "scored": 11.7, "max": 15.0}],
     "scored_total": 16.2, "max_total": 20.0},
    {"code": "21MAB206T", "title": "NUMERICAL METHODS AND ANALYSIS",
     # portal order is by entry: FT-I was entered AFTER FT-II — name sort must win
     "components": [{"name": "FT-I", "entered": "21/Sep/2026", "scored": 5.0, "max": 5.0},
                    {"name": "FT-II", "entered": "07/Sep/2026", "scored": 8.4, "max": 15.0}],
     "scored_total": 13.4, "max_total": 20.0},
    {"code": "21LEM201T", "title": "PROFESSIONAL ETHICS",
     "components": [{"name": "FML-I", "entered": "09/Sep/2026", "scored": 17.5, "max": 20.0}],
     "scored_total": 17.5, "max_total": 20.0},
    {"code": "21CSC203P", "title": "ADVANCED PROGRAMMING PRACTICE",
     "components": [{"name": "FP-I", "entered": "23/Sep/2026", "scored": 7.2, "max": 10.0}],
     "scored_total": 7.2, "max_total": 10.0},
]
PROG = {"Program": "B.Tech.-Computer Science and Engineering with specialization in "
                   "Cloud Computing[UG - FT - ACADEMIC]", "Batch": "2025", "Section": "A"}


# ── formatting ────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw,want", [
    ("04/Sep/2026", "04 Sep"), ("21/Sep/2026", "21 Sep"),
    ("", ""), (None, ""), ("junk", "junk"),
])
def test_fmt_date(mv, raw, want):
    assert mv._fmt_date(raw) == want


@pytest.mark.parametrize("raw,want", [
    (15.0, "15"), (10.0, "10"), (20.0, "20"),
    (15.5, "15.50"),   # fractional maxima keep 2 decimals
])
def test_fmt_max(mv, raw, want):
    assert mv._fmt_max(raw) == want


def test_fmt_score(mv):
    assert mv._fmt_score(11.7) == "11.7" and mv._fmt_score(5) == "5"


# ── IE-1/IE-2 derivation: one pair per SUBJECT, never three IE-1s ────
def test_derive_ie_roles_ft_pair(mv):
    # the repeated family at one max is the exam pair; earliest = IE-1, latest = IE-2
    assert mv._derive_ie_roles(FT) == {"FT-II": "IE-1", "FT-IV": "IE-2"}, \
        mv._derive_ie_roles(FT)


def test_derive_ie_roles_practical_pair(mv):
    # a practical subject: the FP pair is the exam, the wider PBL group is coursework
    assert mv._derive_ie_roles(PRAC) == {"FP-I": "IE-1", "FP-II": "IE-2"}, \
        mv._derive_ie_roles(PRAC)


def test_derive_ie_roles_empty(mv):
    assert mv._derive_ie_roles([]) == {} and mv._derive_ie_roles(None) == {}


def test_derive_ie_roles_single_no_pair(mv):
    assert mv._derive_ie_roles([{"name": "FT-I", "entered": "04/Sep/2026", "max": 5.0}]) == {}


# ── internal-only (/100) courses show a grade, not a running total ────
@pytest.mark.parametrize("pct,want", [
    (93.9, "O"), (91, "O"), (90.9, "A+"), (82, "A+"),
    (47.1, "D"), (12, "F"), (None, ""), ("junk", ""),
])
def test_internal_grade(mv, pct, want):
    assert mv._internal_grade(pct) == want


# ── subject level: title-case, integer maxima, neutral outlier rule ───
@pytest.fixture
def marks(mv):
    v = mv._marks_view(MARKS)
    return mv, v, {s["code"]: s for s in v}


def test_subject_title_and_totals(marks):
    _mv, _v, by = marks
    assert by["21CSS201T"]["title"] == "Computer Organization And Architecture"
    assert by["21CSS201T"]["scored_disp"] == "16.2" and by["21CSS201T"]["max_disp"] == "20"
    assert by["21CSS201T"]["pct"] == 81.0


def test_subject_pct_order(marks):
    _mv, v, _by = marks
    assert [s["pct"] for s in v] == [81.0, 67.0, 87.5, 72.0]


def test_subject_pct_disp_one_decimal(marks):
    # the rendered percent keeps its one decimal: a JS Number would print the
    # float as "81" and the hydrated card disagreed with the no-JS paint.
    _mv, v, _by = marks
    assert [s["pct_disp"] for s in v] == ["81.0", "67.0", "87.5", "72.0"]


def test_single_outlier_accent(mv, marks):
    _mv, v, _by = marks
    # exactly one accent: unique lowest (67.0) AND below the 75 target
    assert [s["code"] for s in v if s["outlier"]] == ["21MAB206T"], \
        [s["code"] for s in v if s["outlier"]]
    v2 = mv._marks_view([MARKS[0], MARKS[2]])  # 81.0 vs 87.5 -> nobody is an outlier
    assert not any(s["outlier"] for s in v2)


# ── component level: name sort beats date order ──────────────────────
def test_component_name_sort_beats_date_order(marks):
    _mv, _v, by = marks
    assert [c["name"] for c in by["21MAB206T"]["components"]] == ["FT-I", "FT-II"]
    assert [c["date_disp"] for c in by["21MAB206T"]["components"]] == ["21 Sep", "07 Sep"]


def test_component_score_and_date_display(marks):
    _mv, _v, by = marks
    coa = {c["name"]: c for c in by["21CSS201T"]["components"]}
    assert coa["FT-I"]["score_disp"] == "4.5" and coa["FT-I"]["max_disp"] == "5"
    assert coa["FT-I"]["date_disp"] == "04 Sep" and coa["FT-I"]["ie"] is None
    assert coa["FT-I"]["derived"] == "" and coa["FT-I"]["confirmed"] is None


# ── no repeated component family => no derived IE at all ──────────────
def test_no_repeated_family_no_derived_ie(marks):
    _mv, _v, by = marks
    coa = {c["name"]: c for c in by["21CSS201T"]["components"]}
    assert coa["FT-II"]["derived"] == "" and coa["FT-II"]["ie"] is None
    pe = by["21LEM201T"]["components"][0]                # Professional Ethics: no tag
    assert pe["ie"] is None and pe["max_disp"] == "20"
    prac = by["21CSC203P"]["components"][0]             # single FP: nothing to pair with
    assert prac["ie"] is None


# ── derived IE pair: earliest -> /50, latest -> /60, middle unlabelled ─
@pytest.fixture
def derived_pair(mv):
    pair = mv._marks_view([{"code": "21MAB206T", "title": "NUMERICAL METHODS AND ANALYSIS",
                            "components": FT, "scored_total": 45.2,
                            "max_total": 60.0}])[0]
    return {c["name"]: c for c in pair["components"]}


def test_derived_ie1_scaling(derived_pair):
    pc = derived_pair
    assert pc["FT-II"]["derived"] == "IE-1" and pc["FT-II"]["ie"]["confirmed"] is False
    assert pc["FT-II"]["ie"]["score_disp"] == "39" and pc["FT-II"]["ie"]["max_disp"] == "50"


def test_derived_ie2_scaling(derived_pair):
    pc = derived_pair
    assert pc["FT-IV"]["derived"] == "IE-2" and pc["FT-IV"]["ie"]["score_disp"] == "34"


def test_derived_middle_repeat_unlabelled(derived_pair):
    pc = derived_pair
    assert pc["FT-III"]["derived"] == "" and pc["FT-III"]["ie"] is None  # middle repeat: no guess
    assert pc["FT-I"]["derived"] == ""                                  # /5 is never an IE


# ── headline: scored/max, or the grade for an internal-only /100 course ─
def test_headline_score_and_max(marks):
    _mv, _v, by = marks
    assert by["21CSS201T"]["head_disp"] == "16.2/20" and by["21CSS201T"]["sub_disp"] == ""
    assert by["21CSS201T"]["internal"] is False and by["21CSS201T"]["grade"] == ""


def test_headline_internal_only_grade(mv):
    internal = mv._marks_view([{"code": "21LEM201T", "title": "PROFESSIONAL ETHICS",
                                "components": [{"name": "FML-II", "entered": "16/Nov/2026",
                                                "scored": 91.0, "max": 100.0}],
                                "scored_total": 91.0, "max_total": 100.0}])[0]
    assert internal["internal"] is True and internal["grade"] == "O"
    assert internal["head_disp"] == "O" and internal["sub_disp"] == "91/100"


# ── confirmed tags beat the derivation (incl. 'neither') ─────────────
def test_confirmed_tag_overrides_derivation(mv):
    tags = {("21CSS201T", "FT-II"): {"role": "IE-2", "raw_max": 60.0, "scaled_max": 15.0}}
    c2 = {c["name"]: c for c in mv._marks_view(MARKS, tags)[0]["components"]}["FT-II"]
    assert c2["confirmed"] == "IE-2" and c2["ie"]["confirmed"] is True
    assert c2["ie"]["max_disp"] == "60" and c2["ie"]["score_disp"] == "46.8"  # 11.7*60/15


def test_confirmed_none_hides_guess(mv):
    tags_none = {("21CSS201T", "FT-II"): {"role": "none", "raw_max": None, "scaled_max": 15.0}}
    c3 = {c["name"]: c for c in mv._marks_view(MARKS, tags_none)[0]["components"]}["FT-II"]
    assert c3["ie"] is None and c3["confirmed"] == "none"  # confirmed refusal hides the guess


# ── dashboard glance: ALL subjects (risk-first), chips, no % ──────────
def test_marks_summary_order_and_chips(mv):
    s = mv._marks_summary(MARKS)
    assert [x["code"] for x in s] == ["21MAB206T", "21CSC203P", "21CSS201T", "21LEM201T"], s
    assert [(x["scored"], x["max"]) for x in s] == \
        [("13.4", "20"), ("7.2", "10"), ("16.2", "20"), ("17.5", "20")], s
    assert all("pct" not in x for x in s)                      # % dropped from the glance
    assert all(x["stale"] is False for x in s)                 # fresh rows never flagged
    assert mv._marks_summary([dict(MARKS[0], stale=True)])[0]["stale"] is True
    assert mv._marks_summary([]) is None


# ── recent: portal "Entered on" is date-only, so last-24h == entered TODAY ──
def test_recent_flags(mv):
    s = mv._marks_summary(MARKS)
    assert all(x["recent"] is False and x["entered"] == "" for x in s), s  # Sep seeds never "today"
    today = _date.today().strftime("%d/%b/%Y")
    fresh = mv._marks_summary([{"code": "21CSC201J", "title": "DATA STRUCTURES",
                                "components": [{"name": "FT-I", "entered": today,
                                                "scored": 4.0, "max": 5.0}],
                                "scored_total": 4.0, "max_total": 5.0}])
    assert fresh[0]["recent"] is True and fresh[0]["entered"], fresh
    stale_fresh = mv._marks_summary([{"code": "21X", "title": "T", "stale": True,
                                      "components": [{"name": "FT-I", "entered": today,
                                                      "scored": 1.0, "max": 5.0}],
                                      "scored_total": 1.0, "max_total": 5.0}])
    assert stale_fresh[0]["recent"] is False  # stale wins the chip


# ── week widget: components entered this Mon-Sun only ─────────────────────
def test_week_marks(mv):
    today = _date.today().strftime("%d/%b/%Y")
    old = (_date.today() - timedelta(days=8)).strftime("%d/%b/%Y")
    wk = mv._week_marks([{"code": "21CSC201J", "components": [
        {"name": "FT-I", "entered": today, "scored": 4, "max": 5},
        {"name": "CT-1", "entered": old, "scored": 4, "max": 5}]}])
    assert [(r["code"], r["name"]) for r in wk] == [("21CSC201J", "FT-I")], wk
    assert mv._week_marks([]) == [] and mv._week_marks(None) == []


# ── class key: year|branch|section (no semester) + per-student fallback ─
def test_class_key(mv):
    assert mv._class_key(PROG, "xx0001") == \
        "2025|Computer Science and Engineering Cloud Computing|A"
    assert "III" not in mv._class_key(PROG, "xx0001")  # semester deliberately excluded
    assert mv._class_key({"Batch": "2025"}, "xx0001") == "net:xx0001"


def test_group_key_unchanged_by_program_short(mv):
    # refactor guard: _group_key output unchanged by the _program_short extraction
    assert mv._group_key({**PROG, "Semester": "III SEMESTER"}) == \
        "Computer Science and Engineering Cloud Computing_2025_3_A"