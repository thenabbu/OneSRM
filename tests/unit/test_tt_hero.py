"""Unit: the timetable NOW-hero must carry the slot's attendance join (_att) —
the renderer's 22px sig block reads hero_status['_att']; a dict-hop drop
rendered the hero statless. Regression guard, no server.
"""
from datetime import datetime as _dt

import pytest


class _Midday(_dt):
    """Pin the clock. This suite is about the attendance join surviving the
    dict hop, not about what time it is when CI runs: the slots below span
    00:00-23:59 and `end` is EXCLUSIVE, so the last minute of every day
    (now_mins == 1439) fell outside the slot and CI at 23:59:45 saw `done`
    instead of `current` — a one-minute-per-day red."""

    @classmethod
    def now(cls, tz=None):
        return _dt(2026, 11, 2, 12, 0, 0)


@pytest.fixture
def hero(app, monkeypatch):
    from app.app import _now_next_from_slots

    monkeypatch.setattr(app, "datetime", _Midday)
    return _now_next_from_slots


def test_kind_is_current(hero):
    h = hero("Tuesday", [
        {"type": "class", "start": "00:00", "end": "23:59",
         "code": "21CSC102T", "name": "OBJECT ORIENTED PROGRAMMING", "location": "",
         "_att": {"code": "21CSC102T", "pct": 82, "cls": "ok", "num": 4}}])
    assert h and h.get("kind") == "current", str(h)


def test_att_rides_along(hero):
    h = hero("Tuesday", [
        {"type": "class", "start": "00:00", "end": "23:59",
         "code": "21CSC102T", "name": "OBJECT ORIENTED PROGRAMMING", "location": "",
         "_att": {"code": "21CSC102T", "pct": 82, "cls": "ok", "num": 4}}])
    assert h.get("_att", {}).get("num") == 4, str(h.get("_att"))


def test_missing_att_tolerated(hero):
    # custom/never-joined slot: hero must still render without _att
    h = hero("Tuesday", [
        {"type": "class", "start": "00:00", "end": "23:59",
         "code": "X", "name": "N", "location": ""}])
    assert h and h.get("kind") == "current" and "_att" not in h, str(h)