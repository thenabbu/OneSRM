"""healthz suite — GET /healthz, the container healthcheck probe.

Offline: no portal, no network (socket.connect is booby-trapped in one check).
Contract: no auth, SELECT 1 only, 503 on DB failure, DEBUG logging for the
probe, and ERROR on a real 5xx fault.
"""
import logging
import socket
import sqlite3
from unittest import mock

from _seed import mint_token, seed


class Cap(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _with_http_records(fn, level=logging.DEBUG):
    """Capture opensrm.http records at `level`, restoring the logger after."""
    logger = logging.getLogger("opensrm.http")
    cap = Cap()
    previous = logger.level
    logger.addHandler(cap)
    logger.setLevel(level)
    try:
        fn()
    finally:
        logger.removeHandler(cap)
        logger.setLevel(previous)
    return cap.records


def test_no_auth_tiny_body(app):
    seed()
    response = app.app.test_client().get("/healthz")
    assert response.status_code == 200, \
        f"GET /healthz without a cookie must be 200, got {response.status_code}"
    assert response.get_json() == {"status": "ok"}, response.data
    assert response.headers.get("Content-Type", "").startswith("application/json"), \
        response.headers.get("Content-Type")
    assert len(response.data) <= 32, \
        f"health body must stay tiny, got {len(response.data)}B: {response.data!r}"


def test_valid_session_does_not_change_probe(app):
    seed()
    client = app.app.test_client()
    client.set_cookie("srm_session", mint_token())
    response = client.get("/healthz")
    assert response.status_code == 200, \
        f"a valid session must not change the probe: {response.status_code}"
    assert response.get_json() == {"status": "ok"}, response.data


def test_no_network_contact(app):
    """SELECT 1 on a file DB must be the entire job — no socket, no portal."""
    seed()
    client = app.app.test_client()

    def boom(*args, **kwargs):
        raise AssertionError("healthz opened a network connection")

    with mock.patch.object(socket.socket, "connect", boom):
        response = client.get("/healthz")
    assert response.status_code == 200, response.status_code
    assert response.get_json() == {"status": "ok"}, response.data


def test_db_failure_is_503_tiny_body(app):
    import app.db as DB
    seed()
    client = app.app.test_client()

    def broken():
        raise sqlite3.OperationalError("disk I/O error")

    with mock.patch.object(DB, "connect", broken):
        response = client.get("/healthz")
    assert response.status_code == 503, f"a dead DB must fail the probe, got {response.status_code}"
    body = response.get_json()
    assert body == {"status": "error"}, f"failure body must stay tiny and leak nothing: {body!r}"
    assert len(response.data) <= 40, len(response.data)


def test_probe_demoted_to_debug(app):
    seed()
    client = app.app.test_client()

    def hit():
        client.get("/healthz")
        client.get("/definitely-not-a-route")

    records = _with_http_records(hit)
    probe = [r for r in records if r.getMessage() == "request"
             and getattr(r, "kv", {}).get("path") == "/healthz"]
    assert probe, f"no opensrm.http record for /healthz: {[r.getMessage() for r in records]}"
    assert all(r.levelno == logging.DEBUG for r in probe), \
        f"/healthz must log at DEBUG: {[(r.levelno, r.getMessage()) for r in probe]}"
    other = [r for r in records if r.getMessage() == "request"
             and getattr(r, "kv", {}).get("path") != "/healthz"]
    assert other and any(r.levelno >= logging.INFO for r in other), \
        f"the demotion must be path-scoped, not global: {[getattr(r, 'kv', {}) for r in other]}"


def test_healthz_5xx_still_logs_error(app):
    """A failing probe is a real fault — ERROR, so NtfyHandler pages."""
    import app.db as DB
    seed()
    client = app.app.test_client()

    def broken():
        raise sqlite3.OperationalError("database is locked")

    with mock.patch.object(DB, "connect", broken):
        records = _with_http_records(lambda: client.get("/healthz"))
    errors = [r for r in records
              if r.levelno == logging.ERROR and r.getMessage() == "request"]
    assert errors, f"a 503 healthz must log at ERROR: {[(r.levelno, r.getMessage()) for r in records]}"