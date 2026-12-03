"""One runnable check for SCOPE-only mode (PORTAL_LOGIN=off).

Diagnosed 2026-11-23: the SRM portal's WAF began answering our logins with
a rejection page ("The requested URL was rejected ... Your support ID is
..."), which the scraper correctly classified as a silent rejection and the
global breaker turned into a cooldown for EVERY account. SCOPE-only mode
stops all portal traffic while SCOPE keeps serving.

Two invariants, each of which fails silently if broken:
  1. No portal request happens — fetch_attendance returns before any portal
     work, and preflight does not reach http_scraper.preflight().
  2. A first-time account still gets a users row. Every SCOPE writer is
     UPDATE-only and write_user_sync is the sole INSERT, so without
     ensure_user_row the whole SCOPE payload lands on zero rows and the app
     looks healthy while storing nothing.

Offline: no network, no portal, own temp DB.
"""
import pytest


@pytest.fixture(autouse=True)
def _scope_features_off(monkeypatch):
    monkeypatch.setenv("SCOPE_FEATURES", "off")


@pytest.fixture
def scraper():
    from app import scraper
    return scraper


@pytest.fixture
def db():
    from app import db
    return db


def test_knob_parsing(scraper, monkeypatch):
    monkeypatch.delenv("PORTAL_LOGIN", raising=False)
    assert scraper.portal_login_enabled() is True, "unset must mean portal ON"
    for off in ("off", "OFF", "0", "false", "disabled", "no", " off "):
        monkeypatch.setenv("PORTAL_LOGIN", off)
        assert scraper.portal_login_enabled() is False, off
    for on in ("on", "1", "true", "enabled", "", "yes"):
        monkeypatch.setenv("PORTAL_LOGIN", on)
        assert scraper.portal_login_enabled() is True, repr(on)


def test_fetch_attendance_makes_no_portal_call(scraper, monkeypatch):
    monkeypatch.setenv("PORTAL_LOGIN", "off")
    from app import http_scraper as H
    called = []

    def _boom(*a, **k):
        called.append(1)
        raise AssertionError("portal was called in SCOPE-only mode")

    monkeypatch.setattr(H, "fetch", _boom)
    res = scraper.fetch_attendance("zz9999", "pw", authorized=True)
    assert called == [], "SCOPE-only must not reach the portal"
    assert res["ok"] is True, res
    assert res["portal_disabled"] is True, res
    # persist_sync reads res["fetched"] directly — it must exist.
    assert res["fetched"] == {}, res
    # Empty keys are what make _merge_fetch_result PRESERVE stored data.
    for key in ("data", "marks", "personal", "subjects"):
        assert not res.get(key), f"{key} must be empty so stored data is kept"


def test_ensure_user_row_creates_then_preserves(app, db):
    app.init_db()
    # row absent -> created; other columns at defaults
    assert db.user_password("ab1234") is None
    db.ensure_user_row("ab1234", "blob-1")
    assert db.user_password("ab1234")["password"] == "blob-1"

    # a second call rotates the password and must NOT wipe sync columns
    db.write_user_sync("ab1234", None, '{"pct": 90}', 123, '{"name": "x"}',
                       "[]", "[]", "[]", "{}", 0)
    db.ensure_user_row("ab1234", "blob-2")
    assert db.user_password("ab1234")["password"] == "blob-2"
    assert db.user_sync_state("ab1234")["attendance_json"] == '{"pct": 90}'
    assert db.user_sync_state("ab1234")["personal_details_json"] == '{"name": "x"}'


def test_scope_write_lands_on_a_created_row(app, db):
    """The bug this mode would have shipped: UPDATE-only SCOPE write on a
    row that does not exist is a silent no-op."""
    app.init_db()
    assert db.user_scope_data("cd5678") is None
    db.ensure_user_row("cd5678", "blob")
    db.write_scope_data("cd5678", '{"getSubjects": {"data": []}}', 999)
    row = db.user_scope_data("cd5678")
    assert row is not None, "SCOPE write vanished — ensure_user_row did not run"
    assert row["scope_fetched_at"] == 999


def test_scope_only_rejects_wrong_password(app, monkeypatch):
    """SCOPE-mode login must verify the password itself. The SCOPE backend
    authenticates on NetID alone, and the portal (the only real check) is
    off, so without this every password works for every NetID."""
    from app.crypto import encrypt_pw
    from app.db import ensure_user_row

    monkeypatch.setenv("PORTAL_LOGIN", "off")
    app.init_db()
    ensure_user_row("ef9012", encrypt_pw("the-real-pw"))
    c = app.app.test_client()
    r = c.post("/api/login", json={"netid": "ef9012", "password": "wrong-pw"})
    assert r.status_code == 401, f"wrong password accepted: {r.status_code}"
    assert "invalid credentials" in r.get_json()["error"], r.get_json()

    r = c.post("/api/login", json={"netid": "ef9012", "password": "the-real-pw"})
    assert r.status_code == 200, f"correct password rejected: {r.status_code} {r.get_json()}"


def test_scope_only_rejects_unknown_account(app, monkeypatch):
    """An account with no stored credential cannot be verified without the
    portal, so it must be refused rather than handed a session."""
    monkeypatch.setenv("PORTAL_LOGIN", "off")
    app.init_db()
    c = app.app.test_client()
    r = c.post("/api/login", json={"netid": "zz0000", "password": "anything"})
    assert r.status_code == 401, f"unknown account got in: {r.status_code}"
    assert "paused" in r.get_json()["error"].lower(), r.get_json()