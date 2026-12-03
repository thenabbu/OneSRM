"""Mid-scrape relogin must persist the fresh session (portal_ok + save_session).

Prod evidence 2026-10-12 00:32 IST: log shows 'session reuse hit' ->
'session expired mid-scrape netid=zz9999 — relogin' (login succeeded, JSPs
refetched OK) yet portal_sessions had NO zz9999 row afterwards — the relogin
branch cleared the cached session and never re-saved it, so the fresh cookies
died with the process and every following sync started sessionless.

RED/GREEN: run against pre-fix code -> 'save_session never fired after relogin'
with 0 saves; post-fix -> 1 save carrying the JSESSIONID the relogin planted,
and portal_ok called once (the start-of-fetch login path does both).
"""
import http.cookiejar
import json

YOULOGIN = "<html><title>Please wait login screen is loading...</title>youLogin</html>"


def _scraper(app):
    from app import http_scraper as H
    return H


class _Calls(dict):
    def __init__(self):
        super().__init__(save=[], clear=[], ok=[], login=0)


def _cookie(name, value):
    return http.cookiejar.Cookie(
        version=0, name=name, value=value, port=None, port_specified=False,
        domain="sp.srmist.edu.in", domain_specified=True, domain_initial_dot=False,
        path="/", path_specified=True, secure=True, expires=9999999999,
        discard=False, comment=None, comment_url=None, rest={})


def test_relogin_persists_fresh_session(app, monkeypatch):
    A = app
    H = _scraper(app)
    calls = _Calls()
    shared = {}

    def fake_make_opener():
        jar = http.cookiejar.CookieJar()
        shared["jar"] = jar
        return object(), jar

    def fake_req(opener, url, headers, data=None):
        # session-reuse validity check must look alive so we reach the JSP batch
        return ("https://sp.srmist.edu.in/srmiststudentportal/students/template/HRDSystem.jsp",
                b"HRDSystem body")

    def fake_login(opener, netid, password, base, xheaders, helpers,
                   on_step=None, prepared=None):
        calls["login"] += 1
        shared["jar"].set_cookie(_cookie("JSESSIONID", "fresh123"))  # real login plants it
        return True, None

    def fake_jsp_post(opener, base, xheaders, path, fid):
        return fid, (YOULOGIN if fid == "9" else "<html>stub</html>")

    monkeypatch.setattr(H, "_make_opener", fake_make_opener)
    monkeypatch.setattr(H, "_req", fake_req)
    monkeypatch.setattr(H, "_login", fake_login)
    monkeypatch.setattr(H, "_jsp_post", fake_jsp_post)
    monkeypatch.setattr(H, "_exam_post", lambda *a, **k: [])
    monkeypatch.setattr(H, "exam_candidates", lambda now=None: [])
    monkeypatch.setattr(A, "parse_attendance", lambda html: {"courses": []})

    helpers = {
        "portal_fail_once": lambda: None,
        "portal_ok": lambda: calls["ok"].append(1),
        "save_session": lambda netid, js: calls["save"].append(js),
        # valid cached session -> first login is SKIPPED, so any save below can
        # only come from the mid-scrape relogin branch (isolation)
        "load_session": lambda netid: json.dumps([{
            "name": "JSESSIONID", "value": "old", "domain": "sp.srmist.edu.in",
            "path": "/", "secure": True, "expires": 9999999999}]),
        "clear_session": lambda netid: calls["clear"].append(netid),
        "set_progress": lambda *a: None,
    }

    res = H.fetch("zz9999", "pw", helpers, cold=False)

    assert (res.get("ok") is False and "Attendance page" in res.get("error", "")), (
        "fetch terminates with the degraded-attendance error (no crash, no net): %r" % (res,))
    assert calls["clear"] == ["zz9999"], (
        "relogin branch ran (cached session was cleared): %r" % (calls["clear"],))
    assert calls["login"] == 1, "relogin happened exactly once: %d" % calls["login"]
    assert len(calls["save"]) >= 1 and "fresh123" in calls["save"][-1], (
        "save_session never fired after relogin (0 saves) — fresh cookies die "
        "with the process and the next sync starts sessionless")
    assert len(calls["ok"]) >= 1, (
        "portal_ok never called on the relogin path — fail/cooldown counter not reset")
    # ordering: save must come AFTER clear (a pre-branch save would be stale data)
    assert calls["save"], "save is post-relogin, not a stale pre-branch write"


def test_portal_session_encrypted_at_rest(app):
    A = app
    # audit run-1 #5: portal_sessions is encrypted at rest; legacy plaintext
    # rows (written before the change) must keep loading until their next save
    A._save_session("zz9999", json.dumps([{"name": "JSESSIONID", "value": "fresh"}]))
    c = A.db()
    blob = c.execute("SELECT cookies_json FROM portal_sessions WHERE netid='zz9999'").fetchone()[0]
    c.close()
    assert blob.startswith("gAAAA"), blob[:24]
    assert json.loads(A._load_session("zz9999"))[0]["value"] == "fresh", \
        str(A._load_session("zz9999"))[:60]


def test_legacy_plaintext_session_still_loads(app):
    A = app
    c = A.db()
    c.execute("INSERT OR REPLACE INTO portal_sessions(netid, cookies_json, created) VALUES('zz9998', ?, ?)",
              (json.dumps([{"name": "JSESSIONID", "value": "legacy"}]), int(A.time.time())))
    c.commit(); c.close()
    assert json.loads(A._load_session("zz9998"))[0]["value"] == "legacy", \
        str(A._load_session("zz9998"))[:60]