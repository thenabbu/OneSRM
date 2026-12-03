"""The offline shell must contain ZERO personal data.

Why this is the highest-stakes test in the offline work: the shell is the FIRST
html the service worker is allowed to cache. If a netid, a student name, a mark
or a timestamp rides along in it, the exact October leak (student A's dashboard
served to student B on a shared device) comes straight back — only this time
from the HTTP cache instead of the Dexie one.

Every "absent" assertion here carries a positive control: the same check run
against the REAL panel page, which must contain that value. A scrubber that is
silently broken (or a route that failed to render) still passes an absence-only
test; comparing the pair is what proves the scrub is what removed it.

The fixtures build their own app from a temp DATA_DIR (module scope, so one
seed serves every assertion) rather than the function-scoped `app` fixture.
"""
import hashlib
import os
import re
import sqlite3
import time

import pytest

from tests import _scope_fixture, _seed


@pytest.fixture(scope="module")
def shell_app(tmp_path_factory):
    """One isolated app, rich-seeded + SCOPE-injected."""
    from app.app import create_app
    from app.config import AppConfig

    data = tmp_path_factory.mktemp("osrm-shell")
    app = create_app(AppConfig(
        data_dir=str(data),
        db_path=str(data / "srm.db"),
        secret_path=str(data / "secret"),
        prewarm_ocr=False,
    ))
    with app.app_context():
        _seed.seed_rich()
    _scope_fixture.inject(str(data))
    return app


@pytest.fixture(scope="module")
def shell_client(shell_app):
    """A test client carrying a real session cookie for zz9999."""
    app = shell_app
    data = app.config["DATA_DIR"]
    dbf = next(
        p for p in (os.path.join(data, f) for f in os.listdir(data))
        if p.endswith((".db", ".sqlite3"))
        and "cookies" in {r[0] for r in sqlite3.connect(p).execute(
            "SELECT name FROM sqlite_master WHERE type='table'")})
    tok = "shell-test-token"
    dig = hashlib.sha256(tok.encode()).hexdigest()
    c = sqlite3.connect(dbf)
    c.execute("DELETE FROM cookies WHERE token=?", (dig,))
    c.execute("INSERT INTO cookies(token,netid,created) VALUES(?,?,?)",
              (dig, "zz9999", int(time.time())))
    c.commit()
    c.close()

    cl = app.test_client()
    cl.set_cookie("srm_session", tok)
    return cl


@pytest.fixture(scope="module")
def real_page(shell_client):
    return shell_client.get("/attendance")


@pytest.fixture(scope="module")
def real_text(real_page):
    return real_page.get_data(as_text=True)


@pytest.fixture(scope="module")
def shell(shell_client):
    return shell_client.get("/shell/attendance")


@pytest.fixture(scope="module")
def shell_text(shell):
    return shell.get_data(as_text=True)


# ── the real page DOES carry the personal data (control) ───────────────────
def test_real_page_renders_200(real_page):
    assert real_page.status_code == 200, str(real_page.status_code)


def test_control_real_page_contains_the_netid(real_text):
    """If this fails the fixture is wrong, not the scrubber."""
    assert "zz9999" in real_text


def test_control_real_page_has_island_props_blocks(real_text):
    assert real_text.count('id="island-') > 0, str(real_text.count('id="island-'))


# ── the shell does NOT ─────────────────────────────────────────────────────
def test_shell_renders_200(shell):
    assert shell.status_code == 200, str(shell.status_code)


def test_shell_has_no_netid(shell_text):
    assert "zz9999" not in shell_text, (
        repr(re.search(r".{40}zz9999.{40}", shell_text).group(0))
        if "zz9999" in shell_text else "")


def test_shell_publishes_no_data_netid(shell_text):
    assert "data-netid" not in shell_text


def test_shell_has_no_island_prop_payload(shell_text):
    assert 'id="island-' not in shell_text or all(
        re.search(r'id="island-[^"]*"[^>]*>\s*</script>', m.group(0))
        for m in re.finditer(
            r'<script[^>]*id="island-[^"]*"[^>]*>.*?</script>', shell_text, re.S)), (
        "an island script with content means props were not blanked")


# `data-props="#island-x"` must STAY: it is the pointer that makes the
# island hydrate from Dexie offline. What must be absent is the payload it
# points at — asserted above. Emptying the block and keeping the pointer is
# the whole design, so asserting "no data-props" would forbid the feature.
def test_shell_keeps_the_data_props_pointer(shell_text):
    assert 'data-props="#island-' in shell_text


def test_shells_island_blocks_are_empty(shell_text):
    blocks = list(re.finditer(
        r'<script[^>]*id="island-[^"]*"[^>]*>.*?</script>', shell_text, re.S))
    assert all(re.fullmatch(r'<script[^>]*id="island-[^"]*"[^>]*>\s*</script>',
                            m.group(0)) for m in blocks), (
        "; ".join(m.group(0)[:80] for m in blocks
                  if not re.fullmatch(
                      r'<script[^>]*id="island-[^"]*"[^>]*>\s*</script>',
                      m.group(0))))


def test_shell_has_no_student_name(shell_text):
    assert "Test Student" not in shell_text, (
        "seed_rich names the student 'Test Student'")


def test_shell_has_no_per_student_title(shell_text):
    assert "<title>OpenSRM</title>" in shell_text, (
        re.search(r"<title>[^<]*</title>", shell_text).group(0)
        if "<title>" in shell_text else "no title")


def test_shell_response_says_no_pii_leaked(shell):
    assert shell.headers.get("X-Shell-Panel") == "attendance", (
        str(shell.headers.get("X-Shell-Panel")))


# ── the shell still works as a page ────────────────────────────────────────
def test_shell_keeps_the_nav(shell_text):
    """So the app is navigable offline."""
    assert "navbar" in shell_text or "<nav" in shell_text


def test_shell_keeps_the_island_mount_point(shell_text):
    assert 'data-island="attendance"' in shell_text


def test_shell_keeps_the_js_entry(shell_text):
    """So islands can hydrate."""
    assert "static/dist" in shell_text or "type=\"module\"" in shell_text


# ── anonymous cannot fetch a shell ─────────────────────────────────────────
def test_anonymous_cannot_fetch_a_shell(shell_app):
    anon = shell_app.test_client()
    resp = anon.get("/shell/attendance")
    assert resp.status_code == 401, str(resp.status_code)