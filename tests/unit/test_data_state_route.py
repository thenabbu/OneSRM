"""`GET /api/data/state` — the answer the dashboard now asks for instead of
reading `data-ts` out of its own markup.

Three properties, and each one is a way this route could have gone wrong:

  * an anonymous caller is refused, so it can never be a probe for somebody
    else's freshness;
  * the verdict is the SAME window `/api/refresh` caches on, so a check and a
    reload can never disagree;
  * it answers, it starts nothing — the whole point of moving the decision to
    the server is that a page can ask cheaply and often.

Self-contained: temp DATA_DIR, one seeded account, no server/network.
"""
import time

import pytest

NETID = "t_datastate"


@pytest.fixture
def client(app, monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_STALE_S", "0")   # never touch the portal
    monkeypatch.setenv("SCOPE_FEATURES", "off")
    from app import db

    with db.transaction() as c:
        c.execute("INSERT OR REPLACE INTO users(netid, password, attendance_json, last_fetch)"
                  " VALUES(?,?,?,?)", (NETID, "x", "{}", int(time.time())))

    # A real session cookie: `make_session_token` stores sha256(token) and the
    # browser keeps the raw one, so the client has to send the raw string back.
    cl = app.app.test_client()
    cl.set_cookie("srm_session", app.make_session_token(NETID))
    return cl, db


def test_anonymous_caller_is_refused(app):
    # `require_login` sends an anonymous caller to /login — the same gate every
    # other signed-in route has, so this route leaks nothing to a stranger.
    anon = app.app.test_client().get("/api/data/state")
    assert anon.status_code == 302 and "/login" in anon.headers.get("Location", ""), \
        f"status={anon.status_code} to={anon.headers.get('Location')}"


def test_signed_in_caller_gets_a_verdict(client):
    cl, _db = client
    r = cl.get("/api/data/state")
    body = r.get_json() or {}
    assert r.status_code == 200 and body.get("ok") is True, \
        f"status={r.status_code} body={body}"


def test_just_synced_data_is_fresh(client):
    cl, _db = client
    body = cl.get("/api/data/state").get_json() or {}
    assert body.get("stale") is False, f"age_s={body.get('age_s')}"


def test_verdict_carries_the_window(client):
    cl, _db = client
    body = cl.get("/api/data/state").get_json() or {}
    assert isinstance(body.get("window_s"), int)


def test_older_than_window_is_stale(client):
    cl, db = client
    body = cl.get("/api/data/state").get_json() or {}
    # Older than the window: the same comparison /api/refresh caches on.
    with db.transaction() as c:
        c.execute("UPDATE users SET last_fetch=? WHERE netid=?",
                  (int(time.time()) - body["window_s"] - 60, NETID))
    body = cl.get("/api/data/state").get_json() or {}
    assert body.get("stale") is True, f"age_s={body.get('age_s')}"


def test_never_synced_is_stale_with_no_age(client):
    cl, db = client
    with db.transaction() as c:
        c.execute("UPDATE users SET last_fetch=0 WHERE netid=?", (NETID,))
    body = cl.get("/api/data/state").get_json() or {}
    # Never synced: no age at all, and that is stale, not an error.
    assert body.get("stale") is True and body.get("age_s") is None, f"body={body}"