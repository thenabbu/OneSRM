"""Observability suite — counters/timers, /internal/metrics auth,
usage_events retention, and every >=400 status line carrying error=.

Offline: the portal fetch is stubbed (never the network), no server, no
browser.
"""
import logging
import threading
import time

import pytest


class _Cap(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, r):
        self.records.append(r)


@pytest.fixture
def m():
    from app import metrics
    metrics.reset()
    yield metrics
    metrics.reset()


@pytest.fixture
def http(monkeypatch):
    """The HTTP scraper module plus an app facade rebind seam.

    Tests swap A.fetch_attendance / A._fetch_rich_optimized / parse_* on the
    facade; the scraper resolves those through the facade at call time.
    """
    from app import http_scraper
    monkeypatch.setenv("SYNC_QUEUE_WAIT_S", "0")
    return http_scraper


# ── counters are thread-safe (contract: thread-safe in-process counters) ──
def test_counters_thread_safe(m):
    def worker():
        for _ in range(500):
            m.inc("opensrm_sync_total", pipeline="http", result="ok", error="")
            m.observe("opensrm_sync_duration_seconds", 0.01, pipeline="http")

    ts = [threading.Thread(target=worker) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    got = m.get("opensrm_sync_total", pipeline="http", result="ok", error="")
    assert got == 4000, f"8x500 incs must total 4000, got {got}"
    assert m.hist_count("opensrm_sync_duration_seconds", pipeline="http") == 4000, \
        f"8x500 observes must total 4000, got {m.hist_count('opensrm_sync_duration_seconds', pipeline='http')}"


# ── sync outcome + duration via a stubbed fetch (never the network) ──────
def test_sync_counter_http_ok(app, http, m, monkeypatch):
    app._portal_ok()
    monkeypatch.setattr(
        http, "fetch",
        lambda *a, **k: {"ok": True, "data": {"courses": [{"code": "T1"}]},
                         "personal": {}, "courses": [], "marks": [{"code": "T1"}],
                         "subjects": {}, "fetched": int(time.time())})
    res = app.fetch_attendance("zz9999", "pw")
    assert res.get("ok"), res
    got = m.get("opensrm_sync_total", pipeline="http", result="ok", error="")
    assert got == 1, f"pipeline=http result=ok must be 1, got {got}"
    d = m.hist_count("opensrm_sync_duration_seconds", pipeline="http")
    assert d == 1, f"duration timer must have 1 observation, got {d}"


def test_sync_counter_error_class(app, http, m, monkeypatch):
    app._portal_ok()
    monkeypatch.setattr(
        http, "fetch",
        lambda *a, **k: {"ok": False,
                         "error": "invalid credentials — check your NetID/password"})
    res = app.fetch_attendance("zz9991", "pw")
    assert not res.get("ok"), res
    got = m.get("opensrm_sync_total", pipeline="http", result="error", error="auth")
    assert got == 1, f"error class auth must be counted, got {got}"
    other = m.get("opensrm_sync_total", pipeline="http", result="error", error="other")
    assert other == 0, f"no sync may fall into class other, got {other}"

    # typed results: kind (the KIND_STATUS vocabulary) wins as the label
    monkeypatch.setattr(
        http, "fetch",
        lambda *a, **k: app.sync_error(
            "bad_credentials", "invalid credentials — check your NetID/password"))
    res = app.fetch_attendance("zz9991b", "pw")
    assert not res.get("ok"), res
    got = m.get("opensrm_sync_total", pipeline="http", result="error",
                error="bad_credentials")
    assert got == 1, f"typed kind must win as the error label, got {got}"


def test_sync_counter_playwright(app, http, m, monkeypatch):
    app._portal_ok()

    def _raise(*a, **k):
        raise http.HttpScraperError("transport boom")

    async def _pw(netid, password, cold=True):
        return {"ok": False, "error": "captcha OCR failed — try again"}

    monkeypatch.setattr(http, "fetch", _raise)
    monkeypatch.setattr(app, "_fetch_rich_optimized", _pw)
    # the fallback is archived off by default — this test opts it in
    monkeypatch.setenv("PLAYWRIGHT_FALLBACK", "enabled")
    try:
        res = app.fetch_attendance("zz9992", "pw")
    finally:
        app._portal_ok()
    assert not res.get("ok"), res
    got = m.get("opensrm_sync_total", pipeline="playwright", result="error",
                error="captcha")
    assert got == 1, \
        f"HttpScraperError fallback must record pipeline=playwright error=captcha, got {got}"


def test_scrape_lock_rejection(app, m):
    assert app._scrape_lock.acquire(blocking=False)
    try:
        res = app.fetch_attendance("zz9993", "pw")
    finally:
        app._scrape_lock.release()
    assert "Sync in progress" in res.get("error", ""), res
    got = m.get("opensrm_scrape_lock_rejections_total", op="sync")
    assert got == 1, f"a busy scrape lock must be counted, got {got}"


def test_preflight_fates(http, m, monkeypatch):
    monkeypatch.setattr(http, "_route", lambda: ("https://sp.srmist.edu.in", {}))
    monkeypatch.setattr(http, "_make_opener", lambda: (object(), object()))
    monkeypatch.setattr(http, "_prepare", lambda *a, **k: {"ocr": ""})
    http.preflight("zz9995")
    assert m.get("opensrm_preflight_total", outcome="wasted") == 1, \
        "empty-OCR preflight must count as wasted"
    monkeypatch.setattr(http, "_prepare", lambda *a, **k: {"ocr": "1234"})
    http.preflight("zz9995")
    assert m.get("opensrm_preflight_total", outcome="ready") == 1, \
        "stored warm login must count as ready"

    http._PREFLIGHT["zz9995"] = {"opener": object(), "jar": object(),
                                 "ctx": {"ocr": "1234"}, "ts": time.time()}
    assert http.take_preflight("zz9995") is not None, "fresh entry must be consumed"
    assert m.get("opensrm_preflight_total", outcome="consumed") == 1, \
        "fresh take must count as consumed"
    http._PREFLIGHT["zz9995"] = {"opener": object(), "jar": object(),
                                 "ctx": {"ocr": "1234"},
                                 "ts": time.time() - 999}
    assert http.take_preflight("zz9995") is None, "stale entry must be dropped"
    assert m.get("opensrm_preflight_total", outcome="wasted") == 2, \
        "stale take must count as wasted (stored but never consumed)"
    http._PREFLIGHT.pop("zz9995", None)


def test_parse_empty(app, http, m, monkeypatch):
    class _Jar(list):
        pass

    monkeypatch.setattr(http, "_make_opener", lambda: (object(), _Jar()))
    monkeypatch.setattr(
        http, "_req",
        lambda opener, url, headers, data=None, timeout=25: (url, b"<html>stub</html>"))
    monkeypatch.setattr(http, "_login", lambda *a, **k: (True, None))
    monkeypatch.setattr(http, "_jsp_post",
                        lambda opener, base, xheaders, path, fid: (
                            fid, "<html>%s</html>" % fid))
    monkeypatch.setattr(http, "_exam_post", lambda *a, **k: None)
    monkeypatch.setattr(http, "exam_candidates", lambda now=None: [])
    monkeypatch.setattr(http, "_after_login", lambda *a, **k: None)
    helpers = {"portal_fail_once": lambda: None, "portal_ok": lambda: None,
               "save_session": lambda n, j: None, "load_session": lambda n: None,
               "clear_session": lambda n: None, "set_progress": lambda *a: None}

    # attendance page parses to nothing -> sync fails, counter fires
    monkeypatch.setattr(app, "parse_attendance", lambda html: {"courses": []})
    res = http.fetch("zz9994", "pw", helpers, cold=False)
    assert res.get("ok") is False and "Attendance page" in res.get("error", ""), res
    got = m.get("opensrm_parse_empty_total", page="attendance", pipeline="http")
    assert got == 1, f"attendance parse-empty must be counted, got {got}"

    # attendance parses, marks page parses to nothing -> sync ok, counter fires
    monkeypatch.setattr(
        app, "parse_attendance",
        lambda html: {"courses": [{"code": "T1", "name": "T"}], "monthly": []})
    monkeypatch.setattr(app, "parse_marks", lambda html: ([], {}))
    res = http.fetch("zz9994", "pw", helpers, cold=False)
    assert res.get("ok") is True, res
    got = m.get("opensrm_parse_empty_total", page="marks", pipeline="http")
    assert got == 1, f"marks parse-empty must be counted, got {got}"


# ── /internal/metrics auth: unset = off, bare 401, secret works ──────────
def test_metrics_auth(app, m, monkeypatch):
    cap = _Cap()
    logging.getLogger("opensrm.metrics").addHandler(cap)
    cl = app.app.test_client()
    monkeypatch.delenv("METRICS_SECRET", raising=False)
    try:
        r = cl.get("/internal/metrics")
        assert r.status_code == 401 and r.data == b"", \
            f"secret unset -> endpoint OFF: got {r.status_code} body={r.data!r}"
        monkeypatch.setenv("METRICS_SECRET", "s3kr3t-metrics")
        r = cl.get("/internal/metrics")
        assert r.status_code == 401 and r.data == b"", \
            f"no header -> bare 401: got {r.status_code} body={r.data!r}"
        r = cl.get("/internal/metrics", headers={"X-Metrics-Token": "wrong"})
        assert r.status_code == 401 and r.data == b"", \
            f"wrong token -> bare 401: got {r.status_code} body={r.data!r}"
        r = cl.get("/internal/metrics", headers={"X-Metrics-Token": "wro\u00e9ng"})
        assert r.status_code == 401 and r.data == b"", \
            f"non-ASCII token must fail closed as bare 401 (audit #16 class): got {r.status_code}"
        m.reset()
        m.inc("opensrm_sync_total", pipeline="http", result="ok", error="")
        r = cl.get("/internal/metrics", headers={"X-Metrics-Token": "s3kr3t-metrics"})
        assert r.status_code == 200, f"valid token -> 200, got {r.status_code}"
        body = r.data.decode()
        assert "# TYPE opensrm_sync_total counter" in body, body[:300]
        assert 'opensrm_sync_total{error="",pipeline="http",result="ok"} 1' in body, \
            body[:300]
        assert "opensrm_portal_cooldown_seconds" in body, "cooldown gauge must render"
        assert r.headers["Content-Type"].startswith("text/plain"), \
            r.headers["Content-Type"]
    finally:
        logging.getLogger("opensrm.metrics").removeHandler(cap)
    hits = [r for r in cap.records if "metrics auth failed" in r.getMessage()]
    assert hits, "every metrics auth failure must log a WARNING with its reason"


# ── usage_events retention: env-configurable, once a day, count logged ──
def test_usage_retention(app, monkeypatch):
    monkeypatch.delenv("USAGE_EVENTS_RETENTION_DAYS", raising=False)
    assert app._usage_retention_days() == 365, \
        f"default retention must be 365 days, got {app._usage_retention_days()}"
    now = int(time.time())
    c = app.db()
    c.execute("DELETE FROM usage_events")
    c.execute("INSERT INTO usage_events(ts, day, user, event) VALUES(?,?,?,?)",
              (now - 400 * 86400, "2025-09-10", "", "ancient"))
    c.execute("INSERT INTO usage_events(ts, day, user, event) VALUES(?,?,?,?)",
              (now, "today", "", "fresh"))
    c.commit()
    c.close()

    cap = _Cap()
    logging.getLogger("opensrm").addHandler(cap)
    try:
        app._usage_prune_last = 0.0
        app._track("retention_probe")
        c = app.db()
        rows = [r[0] for r in c.execute("SELECT event FROM usage_events").fetchall()]
        c.close()
        assert "ancient" not in rows and "fresh" in rows, \
            f"400d-old row must be pruned, fresh kept: {rows}"
        pruned = [r.getMessage() for r in cap.records
                  if "usage_events pruned" in r.getMessage()]
        assert any("rows=1" in msg and "retention_days=365" in msg for msg in pruned), \
            f"pruned count must be logged with the window: {pruned}"

        # at most once a day: a second _track in the same slot prunes nothing
        c = app.db()
        c.execute("INSERT INTO usage_events(ts, day, user, event) VALUES(?,?,?,?)",
                  (now - 400 * 86400, "2025-09-10", "", "ancient"))
        c.commit()
        c.close()
        app._track("retention_probe")
        c = app.db()
        rows = [r[0] for r in c.execute("SELECT event FROM usage_events").fetchall()]
        c.close()
        assert "ancient" in rows, f"second prune in the same day must be a no-op: {rows}"
        app._usage_prune_last = 0.0     # next day: slot re-armed
        app._track("retention_probe")
        c = app.db()
        rows = [r[0] for r in c.execute("SELECT event FROM usage_events").fetchall()]
        c.close()
        assert "ancient" not in rows, f"re-armed slot must prune again: {rows}"

        # env override
        monkeypatch.setenv("USAGE_EVENTS_RETENTION_DAYS", "30")
        assert app._usage_retention_days() == 30, app._usage_retention_days()
        c = app.db()
        c.execute("INSERT INTO usage_events(ts, day, user, event) VALUES(?,?,?,?)",
                  (now - 40 * 86400, "old", "", "over30"))
        c.execute("INSERT INTO usage_events(ts, day, user, event) VALUES(?,?,?,?)",
                  (now - 10 * 86400, "ok", "", "under30"))
        c.commit()
        c.close()
        app._usage_prune_last = 0.0
        app._track("retention_probe")
        c = app.db()
        rows = [r[0] for r in c.execute("SELECT event FROM usage_events").fetchall()]
        c.close()
        assert "over30" not in rows and "under30" in rows, \
            f"USAGE_EVENTS_RETENTION_DAYS=30 must keep 10d and drop 40d: {rows}"
    finally:
        logging.getLogger("opensrm").removeHandler(cap)
        app._usage_prune_last = 0.0


# ── every >=400 status line carries error= (the logging-gap rule) ────────
def test_status_line_reasons(app):
    cap = _Cap()
    logging.getLogger("opensrm.http").addHandler(cap)
    cl = app.app.test_client()
    try:
        r404 = cl.get("/definitely-not-a-route")
        assert r404.status_code == 404, r404.status_code
        rpf = cl.post("/api/login/preflight", json={"netid": "BAD-NETID!!"})
        assert rpf.status_code == 400, rpf.status_code
        rpg = cl.post("/api/login/progress", json={"attempt": "!!"})
        assert rpg.status_code == 400, rpg.status_code
        rtick = cl.post("/internal/push/tick")
        assert rtick.status_code == 401 and rtick.data == b"", \
            (rtick.status_code, rtick.data)
    finally:
        logging.getLogger("opensrm.http").removeHandler(cap)
    lines = [r for r in cap.records if r.getMessage() == "request"
             and getattr(r, "kv", {}).get("status", 0) >= 400]
    assert len(lines) >= 4, f"expected >=4 status lines, got {len(lines)}"
    missing = [dict(r.kv) for r in lines if not r.kv.get("error")]
    assert not missing, f">=400 status lines without error=: {missing}"
    kv = [dict(r.kv) for r in lines]
    assert any(k["status"] == 404 and k["error"] == "http_404" for k in kv), kv
    assert any(k["status"] == 400 and k["error"] == "invalid netid" for k in kv), kv
    assert any(k["status"] == 400 and k["error"] == "invalid attempt token"
               for k in kv), kv
    tick = [k for k in kv if k["status"] == 401 and "tick auth failed" in k["error"]]
    assert tick, \
        "the deliberately bare tick 401 must still carry its reason on the LOG line"


# ── tab beacon + per-user labels ─────────────────────────────────────
def _tab_count(app):
    with app.app.app_context():
        c = app.db()
        try:
            return c.execute(
                "SELECT COUNT(*) FROM usage_events WHERE event='tab_view'"
            ).fetchone()[0]
        finally:
            c.close()


def test_user_label_is_hashed(app):
    """The metric label must never be the netid: this repo is public and its
    dashboards are LAN-served. Proves the handle is stable, distinct, opaque."""
    a = app._user_label("ng2776")
    assert a == app._user_label("ng2776"), "label must be stable for one user"
    assert a != app._user_label("ng2777"), "different users must not collide"
    assert "ng2776" not in a, f"netid leaked into the label: {a}"
    assert a.startswith("u") and len(a) == 11, f"unexpected label shape: {a}"
    assert app._user_label("") == "anonymous", \
        "logged-out traffic needs its own series"


def test_tab_beacon(app):
    """POST /api/track/tab: allowlisted tabs record, junk does not, the
    response is 204 on EVERY path, and the per-user floor suppresses floods."""
    cl = app.app.test_client()
    # set_cookie, NOT a raw Cookie header: Werkzeug's test client does not
    # parse a hand-built header into request.cookies here, so the raw form
    # silently authenticates as nobody and every assertion below would test
    # the logged-out path instead of the one it names.
    cl.set_cookie("srm_session", app.make_session_token("zz9999"), domain="localhost")

    app._tab_beacon_last.clear()
    before = _tab_count(app)
    r = cl.post("/api/track/tab", json={"tab": "marks"})
    assert r.status_code == 204, f"valid tab must be 204, got {r.status_code}"
    assert _tab_count(app) == before + 1, "valid tab must be recorded"

    # junk tab: still 204 (never an error to the UI) but NOT recorded
    app._tab_beacon_last.clear()
    mid = _tab_count(app)
    r = cl.post("/api/track/tab", json={"tab": "<script>"})
    assert r.status_code == 204, "junk tab must still answer 204"
    assert _tab_count(app) == mid, "a non-allowlisted tab must not be recorded"

    # flood floor: three rapid switches to another tab record at most once
    app._tab_beacon_last.clear()
    start = _tab_count(app)
    for _ in range(3):
        cl.post("/api/track/tab", json={"tab": "fees"})
    assert _tab_count(app) - start <= 1, \
        f"per-user 2s floor must suppress a burst, recorded {_tab_count(app) - start}"

    # logged out: 204, nothing recorded
    app._tab_beacon_last.clear()
    out = _tab_count(app)
    fresh = app.app.test_client()          # a NEW client with no cookie = logged out
    r = fresh.post("/api/track/tab", json={"tab": "attendance"})
    assert r.status_code == 204, "logged-out beacon must still be 204"
    assert _tab_count(app) == out, "logged-out beacon must not record a tab"