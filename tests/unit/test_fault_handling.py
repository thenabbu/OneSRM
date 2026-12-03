"""Fault-handling regression suite — guards the fixes from the Oct 2026
reliability audit (error-audit.md: B1-B6, B9-B11, S25; prod-forensics S1-S3).

Every check here failed (or could crash prod) on origin/main:
  * _semester_int("") raised IndexError -> 500 on / and timetable APIs (B5)
  * index()/api_marks json.loads were unguarded -> one corrupt stored row
    500'd the dashboard on every load (B1-B4)
  * marks_json had no preserve-if-empty -> a parse failure wiped stored
    marks silently (B6)
  * api_refresh wrote fresh subjects regardless of the merge -> a hot-only
    refresh with a failed marks parse wiped stored subjects_json (R1)
  * http_scraper parsed the STALE body after a mid-scrape relogin (S25)
  * no @app.errorhandler existed -> unhandled exceptions left no opensrm line

Offline: fetch_attendance is stubbed where a route needs it; no portal calls.
"""
import json
import logging
import time
from pathlib import Path

import pytest

from tests._seed import mint_token, seed

REPO = Path(__file__).resolve().parent.parent.parent


@pytest.fixture(autouse=True)
def _no_cache_window(monkeypatch):
    """This suite pins what a REAL refresh writes (stubbed fetch + seed's fresh
    last_fetch) — opt out of SYNC_MIN_INTERVAL_S or every refresh here would
    answer from the cache window and never call the stub."""
    monkeypatch.setenv("SYNC_MIN_INTERVAL_S", "0")

FAKE_EMPTY = {"ok": True, "data": {"courses": [], "monthly": [], "period": None},
              "personal": {}, "photo": "", "courses": [], "marks": [],
              "subjects": {}, "fetched": int(time.time())}
FAKE_NEW = dict(FAKE_EMPTY, marks=[{"code": "1CSC999", "name": "Fresh"}])
STORED = [{"code": "1CSC301", "name": "Stored"}]


# ── helpers: pure functions ──────────────────────────────────────────
def test_semester(app):
    assert app._semester_int("III SEMESTER") == 3
    assert app._semester_int("") == 0, "empty semester must be 0, not IndexError"
    assert app._semester_int(None) == 0, "None semester must be 0"
    assert app._semester_int("  ") == 0
    assert app._semester_int("ZZ") == 0


def test_jload(app):
    assert app._jload('{"a": 1}', {}) == {"a": 1}
    assert app._jload("{not json", []) == [], "corrupt stored row must degrade to default"
    assert app._jload("[1, 2]", {}) == {}, "wrong shape must degrade to default"
    assert app._jload(None, {"x": 1}) == {"x": 1}
    assert app._jload("", []) == []
    assert app._jload('{"a": 1}', []) == [], "dict-for-list shape mismatch must degrade"


def test_fmt(app):
    assert app._fmt_score(11.7) == "11.7"
    assert app._fmt_max(15.0) == "15"
    assert app._fmt_score(None) == "?", "null score must not TypeError into a 500"
    assert app._fmt_max(None) == "?"
    assert app._fmt_score("junk") == "?"


# ── S25: content_html re-derived after mid-scrape relogin ────────────
def test_s25():
    src = (REPO / "app" / "http_scraper.py").read_text()
    n = src.count('content_html = parallel_html.get("9", "")')
    assert n == 2, (
        "S25: content_html must be re-derived after the relogin refetch "
        f"(found {n} assignment(s), expected 2) — without it a successful "
        "refetch parses the dead session's body and 503s with a false "
        "'Attendance page did not load'")


# ── unhandled exceptions: 500 JSON + one opensrm ERROR line ─────────
def test_errorhandler(app):
    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap(level=logging.ERROR)
    logging.getLogger().addHandler(cap)
    try:
        # a fresh app: the global one may have already served a request, and
        # Flask refuses new routes after the first request
        fresh = app.create_app()

        @fresh.route("/__fault_boom")
        def _boom():
            raise RuntimeError("kaboom")

        r = fresh.test_client().get("/__fault_boom")
        assert r.status_code == 500, f"expected 500, got {r.status_code}"
        body = r.get_json(silent=True)
        assert body and body.get("ok") is False, f"expected JSON error body, got {r.data[:120]!r}"
    finally:
        logging.getLogger().removeHandler(cap)
    hits = [x for x in records if "unhandled error" in x.getMessage()]
    assert hits, "errorhandler must emit an opensrm ERROR line with the path"


# ── B1-B4: corrupt stored rows must not 500 the dashboard ───────────
def test_corrupt_rows(app):
    seed()
    c = app.db()
    c.execute("UPDATE users SET attendance_json='not json', "
              "personal_details_json='{broken', marks_json='[1,' "
              "WHERE netid='zz9999'")
    c.commit(); c.close()
    cl = app.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    r = cl.get("/")
    assert r.status_code == 200, f"corrupt stored rows must degrade, not 500 (got {r.status_code})"
    r2 = cl.get("/api/marks")
    assert r2.status_code == 200, f"/api/marks must degrade (got {r2.status_code})"
    assert r2.get_json()["marks"] == [], r2.get_json()


# ── B6: login/refresh preserve stored marks when the fetch returns [] ─
def _set_stored_marks(app):
    seed()
    c = app.db()
    c.execute("UPDATE users SET marks_json=? WHERE netid='zz9999'",
              (json.dumps(STORED),))
    c.commit(); c.close()


def _stored_marks(app):
    c = app.db()
    row = c.execute("SELECT marks_json FROM users WHERE netid='zz9999'").fetchone()
    c.close()
    return json.loads(row[0])


def test_login_preserves_marks(app, monkeypatch):
    _set_stored_marks(app)
    monkeypatch.setattr(app, "fetch_attendance", lambda n, p, **kw: dict(FAKE_EMPTY))
    r = app.app.test_client().post("/api/login",
                                   json={"netid": "zz9999", "password": "pw"},
                                   content_type="application/json")
    assert r.status_code == 200, r.data[:200]
    # preserved rows stay AND carry stale=True (widget's faint-highlight flag)
    assert _stored_marks(app) == [dict(STORED[0], stale=True)], (
        f"empty-marks login must preserve stored marks flagged stale: {_stored_marks(app)}")


def test_login_empty_overwrites_with_data(app, monkeypatch):
    # preserve must not stick: a real fetch still overwrites
    _set_stored_marks(app)
    monkeypatch.setattr(app, "fetch_attendance", lambda n, p, **kw: dict(FAKE_NEW))
    r = app.app.test_client().post("/api/login",
                                   json={"netid": "zz9999", "password": "pw"},
                                   content_type="application/json")
    assert r.status_code == 200, r.data[:200]
    assert _stored_marks(app) == FAKE_NEW["marks"], (
        f"non-empty fetch must overwrite: {_stored_marks(app)}")


def test_refresh_preserves_marks(app, monkeypatch):
    _set_stored_marks(app)
    c = app.db()
    c.execute("UPDATE users SET password=? WHERE netid='zz9999'",
              (app.encrypt_pw("pw"),))
    c.commit(); c.close()
    monkeypatch.setattr(app, "fetch_attendance", lambda n, p, **kw: dict(FAKE_EMPTY))
    cl = app.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    r = cl.post("/api/refresh")
    assert r.status_code == 200, r.data[:200]
    assert r.get_json().get("ok") is True, r.data[:200]
    assert _stored_marks(app) == [dict(STORED[0], stale=True)], (
        f"empty-marks refresh must preserve stored marks flagged stale: {_stored_marks(app)}")


# ── R1: refresh must never overwrite stored subjects with an empty payload ──
# The _merge_fetch_result docstring's named regression: a hot-only refresh
# whose marks-page parse failed returned subjects={} and blanked
# subjects_json on the exact failure that preserved marks_json.
STORED_SUBJ = {"1CSC301": {"name": "Stored Subject"}}


def _set_stored_subjects(app):
    seed()
    c = app.db()
    c.execute("UPDATE users SET subjects_json=?, password=? WHERE netid='zz9999'",
              (json.dumps(STORED_SUBJ), app.encrypt_pw("pw")))
    c.commit(); c.close()


def _stored_subjects(app):
    c = app.db()
    row = c.execute("SELECT subjects_json FROM users WHERE netid='zz9999'").fetchone()
    c.close()
    return json.loads(row[0])


def test_refresh_preserves_subjects(app, monkeypatch):
    _set_stored_subjects(app)
    monkeypatch.setattr(app, "fetch_attendance", lambda n, p, **kw: dict(FAKE_EMPTY))  # subjects={}
    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap(level=logging.INFO)
    lg = logging.getLogger("opensrm.auth")
    lg.addHandler(cap)
    try:
        cl = app.app.test_client()
        cl.set_cookie("srm_session", mint_token())
        r = cl.post("/api/refresh")
    finally:
        lg.removeHandler(cap)
    assert r.status_code == 200 and r.get_json().get("ok") is True, r.data[:200]
    assert _stored_subjects(app) == STORED_SUBJ, (
        "empty-subjects refresh must NOT overwrite stored subjects_json "
        f"(R1 wipe): got {_stored_subjects(app)}")
    # the keep must be visible in opensrm.auth: netid + which columns
    kv_hits = [getattr(x, "kv", {}) for x in records
               if x.getMessage() == "preserve kept stored data"]
    assert any(h.get("netid") == "zz9999" and "subjects_json" in str(h.get("columns", ""))
               for h in kv_hits), (
        f"preserve must log netid+columns to opensrm.auth, got: {kv_hits}")


# ── audit run-1: attendance_json gets the same preserve contract (B6 twin) ──
STORED_ATT = {"courses": [{"code": "1CSC301", "description": "Stored",
                           "max_hours": "40", "attended": "30", "absent": "10"}],
              "monthly": [{"month": "SEP 2026", "present": "9", "absent": "1",
                           "od_present": "0", "od_absent": "0", "ml": "0"}],
              "period": {"from": "01/09/2026", "to": "30/09/2026"},
              "daily_absent": {"SEP 2026": [{"date": "05-09-2026", "hours": "1"}]}}
# the audit repro: fresh course table parses, but the cumulative table and
# drilldowns are blank — used to wipe monthly/period/daily_absent wholesale
FAKE_PARTIAL = dict(FAKE_EMPTY, data={"courses": [{"code": "1NEW999", "description": "Fresh",
                                                   "max_hours": "10", "attended": "8",
                                                   "absent": "2"}],
                                      "monthly": [], "period": None})


def _set_stored_att(app):
    seed()
    c = app.db()
    c.execute("UPDATE users SET attendance_json=? WHERE netid='zz9999'",
              (json.dumps(STORED_ATT),))
    c.commit(); c.close()


def _stored_att(app):
    c = app.db()
    row = c.execute("SELECT attendance_json FROM users WHERE netid='zz9999'").fetchone()
    c.close()
    return json.loads(row[0])


def test_login_preserves_attendance(app, monkeypatch):
    _set_stored_att(app)
    monkeypatch.setattr(app, "fetch_attendance", lambda n, p, **kw: dict(FAKE_PARTIAL))
    r = app.app.test_client().post("/api/login",
                                   json={"netid": "zz9999", "password": "pw"},
                                   content_type="application/json")
    assert r.status_code == 200, r.data[:200]
    att = _stored_att(app)
    assert att["monthly"] == STORED_ATT["monthly"], f"monthly history wiped: {att['monthly']}"
    assert att["period"] == STORED_ATT["period"], f"period anchor wiped: {att['period']}"
    assert att["daily_absent"] == STORED_ATT["daily_absent"], f"drilldown wiped: {att['daily_absent']}"
    assert att["courses"][0]["code"] == "1NEW999", f"fresh courses must write: {att['courses']}"


def test_refresh_attendance_empty_fetch_preserves(app, monkeypatch):
    _set_stored_att(app)
    c = app.db()
    c.execute("UPDATE users SET password=? WHERE netid='zz9999'",
              (app.encrypt_pw("pw"),))
    c.commit(); c.close()
    monkeypatch.setattr(app, "fetch_attendance", lambda n, p, **kw: dict(FAKE_EMPTY))
    cl = app.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    r = cl.post("/api/refresh")
    assert r.status_code == 200 and r.get_json().get("ok") is True, r.data[:200]
    assert _stored_att(app) == STORED_ATT, f"absent data key must preserve stored attendance: {_stored_att(app)}"