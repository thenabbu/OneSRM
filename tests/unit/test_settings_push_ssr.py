"""The reminder card's first paint — the server states must not say "Loading…".

The bug this pins: app/templates/settings.html shipped the literal
"Loading…" and left it there. With public/js blocked (or before push.js ran)
the Settings page showed a loading line forever, while the very same state was
already decidable on the server: no VAPID keys, PUSH_ENABLED off, or a netid
outside PUSH_ALLOW_NETIDS. Only the browser can answer the remaining states
(permission, subscription), so those keep the placeholder.

Self-contained: isolated DATA_DIR, seeded row + minted cookie, no server, no
network, fabricated netid (repo is public).
"""
import json
import re
import time

import pytest

NETID = "zz9999"                      # fabricated — repo is public
PERSONAL = {"Student Name": "TEST STUDENT", "Register No.": "RA0000000000000",
            "Program": "B.Tech. Computer Science", "Batch": "2025",
            "Semester": "III SEMESTER", "Section": "A"}
VAPID = {"VAPID_PRIVATE_KEY": "priv", "VAPID_PUBLIC_KEY": "pub",
         "VAPID_SUBJECT": "mailto:test@example.com"}
PUSH_ENV = ("VAPID_PRIVATE_KEY", "VAPID_PUBLIC_KEY", "VAPID_SUBJECT",
            "PUSH_ENABLED", "PUSH_ALLOW_NETIDS")

NOT_SET_UP = "Class reminders are not set up on this server yet."
SWITCHED_OFF = "Class reminders are switched off on the server for now."
ROLLING_OUT = "Class reminders are rolling out"


def _seed(app):
    c = app.db()
    c.execute("""INSERT OR REPLACE INTO users(netid, password, personal_details_json,
                 attendance_json, last_fetch) VALUES(?,?,?,?,?)""",
              (NETID, "pw", json.dumps(PERSONAL), json.dumps({"courses": []}),
               int(time.time())))
    c.commit()
    c.close()


def _settings_html(app, monkeypatch, env):
    """GET /settings with exactly `env` set among the push knobs."""
    for k in PUSH_ENV:
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    cl = app.app.test_client()
    cl.set_cookie("srm_session", app.make_session_token(NETID))
    return cl.get("/settings").get_data(as_text=True)


def _state_line(html):
    """Text inside #push-state — the line push.js overwrites."""
    m = re.search(r'id="push-state">([^<]*)<', html)
    return None if m is None else m.group(1)


@pytest.fixture
def _seeded(app):
    _seed(app)
    return app


def test_no_vapid_renders_not_set_up(_seeded, monkeypatch):
    line = _state_line(_settings_html(_seeded, monkeypatch, {}))
    assert line == NOT_SET_UP, line
    assert "Loading" not in (line or ""), line


def test_vapid_without_push_enabled_renders_switched_off(_seeded, monkeypatch):
    line = _state_line(_settings_html(_seeded, monkeypatch, VAPID))
    assert line == SWITCHED_OFF, line


def test_allowlist_miss_renders_rolling_out(_seeded, monkeypatch):
    line = _state_line(_settings_html(
        _seeded, monkeypatch,
        {**VAPID, "PUSH_ENABLED": "1", "PUSH_ALLOW_NETIDS": "someoneelse"}))
    assert line.startswith(ROLLING_OUT), line
    assert NETID.upper() not in line, line


def test_decidable_by_the_browser_only_keeps_loading(_seeded, monkeypatch):
    line = _state_line(_settings_html(_seeded, monkeypatch,
                                      {**VAPID, "PUSH_ENABLED": "1"}))
    assert line == "Loading…", line