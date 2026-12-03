"""Unit: the timetable's live marker is ONE running period, on today.

The panels hydrate from props(), so `live` is what the page shows after the
island takes over. api_timetable used to hand props() today=None, so `d ==
today` could only be false and NOTHING was marked live while the server markup
had its own idea — a page whose two paints disagree reads as "every period is
highlighted". This pins the two hosts to the same clock.
"""
from datetime import datetime as _dt

import pytest

DAY = "Monday"   # 2026-11-02 is a Monday


@pytest.fixture
def live(app, monkeypatch):
    from app.static_data import SLOTS
    from app.views.timetable_island import props

    slots = {DAY: {s["period"]: {"code": "21CSS201T", "name": "Comp Org", "location": ""}
                   for s in SLOTS if s["type"] == "class"}}

    def slow_clock(hh, mm):
        """Pin app.datetime to Monday 2026-11-02 HH:MM. The facade holds the
        real class, so an instance would leave `.now()` on the wall clock —
        override now() (same shape as test_tt_hero's _Midday)."""
        class _Fixed(_dt):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 2, hh, mm)

        monkeypatch.setattr(app, "datetime", _Fixed)

    def lives(payload):
        return [r for d in payload["days"] for r in d["rows"]
                if r["kind"] == "class" and r["live"]]

    def at(hh, mm):
        slow_clock(hh, mm)
        return props(slots, SLOTS, app.datetime.now().strftime("%A"))

    return props, slots, SLOTS, lives, at


def test_today_none_marks_nothing_live(live):
    # the bug in one line: today=None must mark NOTHING live (it used to be
    # handed to every row, and a prop that is always equal is a highlight on
    # every row)
    props, slots, SLOTS, lives, _at = live
    assert lives(props(slots, SLOTS, None)) == []


def test_exactly_one_slot_live_during_its_window(live):
    # during period 4 (12:10-13:00) on a Monday: exactly ONE row is live
    _props, _slots, _SLOTS, lives, at = live
    assert len(lives(at(12, 30))) == 1, lives(at(12, 30))


def test_live_slot_is_period_4(live):
    _props, _slots, _SLOTS, lives, at = live
    assert lives(at(12, 30))[0]["start"] == "12:10", lives(at(12, 30))


def test_nothing_live_off_today(live):
    _props, _slots, _SLOTS, _lives, at = live
    p = at(12, 30)
    assert not [r for d in p["days"] if d["day"] != DAY
                for r in d["rows"] if r["kind"] == "class" and r["live"]]


def test_default_day_is_today(live):
    _props, _slots, _SLOTS, _lives, at = live
    assert at(12, 30)["default_day"] == DAY


def test_before_school_nothing_live(live):
    _props, _slots, _SLOTS, lives, at = live
    assert lives(at(8, 0)) == []


def test_after_school_nothing_live(live):
    _props, _slots, _SLOTS, lives, at = live
    assert lives(at(18, 0)) == []


def test_during_break_nothing_live(live):
    # breaks don't get live=true
    _props, _slots, _SLOTS, lives, at = live
    assert lives(at(11, 15)) == []  # inside break 11:10-11:20