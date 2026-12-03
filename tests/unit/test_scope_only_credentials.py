"""SCOPE-only login credential checks (PORTAL_LOGIN=off).

Regression: the password comparison used hmac.compare_digest on str values.
Python rejects non-ASCII str, which turned a valid login into HTTP 500.
The comparison must use UTF-8 bytes and every failure must be a 401.
"""
import pytest

from app.crypto import encrypt_pw
from app.db import ensure_user_row


@pytest.fixture
def scope_only(app, monkeypatch):
    monkeypatch.setenv("PORTAL_LOGIN", "off")
    app.init_db()
    ensure_user_row("ef9012", encrypt_pw("pässw0rd-🔐"))
    return app.app.test_client()


def test_correct_non_ascii_password_is_accepted(scope_only):
    r = scope_only.post("/api/login", json={"netid": "ef9012", "password": "pässw0rd-🔐"})
    assert r.status_code == 200, r.get_json()


def test_wrong_non_ascii_password_is_401(scope_only):
    r = scope_only.post("/api/login", json={"netid": "ef9012", "password": "pässw0rd-🔒"})
    assert r.status_code == 401, r.get_json()
    assert "invalid credentials" in r.get_json()["error"]


def test_non_ascii_input_against_ascii_stored_password_is_401(scope_only):
    ensure_user_row("ab1234", encrypt_pw("plain-ascii-pw"))
    r = scope_only.post("/api/login", json={"netid": "ab1234", "password": "pässw0rd"})
    assert r.status_code == 401, r.get_json()


def test_unknown_account_is_401(scope_only):
    r = scope_only.post("/api/login", json={"netid": "zz0000", "password": "pässw0rd"})
    assert r.status_code == 401, r.get_json()
