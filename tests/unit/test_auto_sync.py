"""The dashboard must refresh stale portal data on its own.

Before this, `fetch_attendance` was only reachable from /api/refresh and
/api/login — a user who never pressed the button kept yesterday's numbers and
saw "(8h ago)" forever. These checks pin the decision logic so a future change
cannot silently drop the kick, while never letting a suite touch the portal.
"""
import pathlib
import re
import sys
import time

from app import auto_sync as auto
from app import db as _db


def test_staleness_window_env(monkeypatch):
    for raw, want in [(None, 900), ("0", 0), ("-5", 0), ("60", 60),
                      (" 120 ", 120), ("junk", 900)]:
        if raw is None:
            monkeypatch.delenv("AUTO_SYNC_STALE_S", raising=False)
        else:
            monkeypatch.setenv("AUTO_SYNC_STALE_S", raw)
        assert auto._stale_after_s() == want, raw


class _FakeThread:
    """Records the spawn and never runs the body: it would hit the portal."""

    started = []

    def __init__(self, target=None, daemon=None, name=None):
        type(self).started.append(name)

    def start(self):
        pass


class _ImmediateThread(_FakeThread):
    """Runs the job inline so the kick body is exercised, not just scheduled."""

    def __init__(self, target=None, daemon=None, name=None):
        type(self).started.append(name)
        self._target = target

    def start(self):
        self._target()


def test_kick_decisions_no_network(monkeypatch):
    # disabled -> never kicks
    monkeypatch.setenv("AUTO_SYNC_STALE_S", "0")
    assert auto.auto_sync_kick_if_stale("ng2776") is False

    # no netid -> never kicks
    monkeypatch.delenv("AUTO_SYNC_STALE_S", raising=False)
    assert auto.auto_sync_kick_if_stale("") is False

    # A stale row kicks at most once (single-flight per account), and a fresh
    # row never kicks. Patch the two seams so nothing reaches the portal.
    _FakeThread.started = []
    monkeypatch.setattr(auto.threading, "Thread", _FakeThread)
    monkeypatch.setenv("AUTO_SYNC_STALE_S", "900")
    auto._running.clear()

    monkeypatch.setattr(_db, "user_last_fetch",
                        lambda netid: {"last_fetch": int(time.time()) - 5000})
    kicked = auto.auto_sync_kick_if_stale("ng2776")
    assert kicked is True, "stale data kicks a refresh"
    assert _FakeThread.started == ["srm-auto-sync"], "kick started exactly one thread"
    assert auto.auto_sync_kick_if_stale("ng2776") is False, \
        "second immediate kick is suppressed (single-flight)"

    auto._running.clear()
    _FakeThread.started = []
    monkeypatch.setattr(_db, "user_last_fetch",
                        lambda netid: {"last_fetch": int(time.time()) - 60})
    assert auto.auto_sync_kick_if_stale("ng2776") is False, "fresh data does not kick"
    assert _FakeThread.started == [], "no thread for fresh data"

    monkeypatch.setattr(_db, "user_last_fetch", lambda netid: {"last_fetch": 0})
    auto._running.clear()
    assert auto.auto_sync_kick_if_stale("ng2776") is True, "never-synced kicks"


def test_kick_body_actually_runs(app, monkeypatch):
    # The `app` fixture imports the facade BEFORE the routes_sync stub goes
    # into sys.modules below. Without it, the kick's first real DB read does
    # `from .app import DB_PATH` lazily, importing app.app while the stub is
    # installed — the facade then binds its routes to the stub lambdas and
    # every later test in the session 500s.
    """The checks above replace Thread with a fake, so `_run` — the body that
    does the actual work — never executed and a broken import inside it was
    invisible (prod logged "cannot import name 'decrypt_pw' from 'app.db'" on
    every kick, silently, for as long as the file existed)."""
    ran = []
    auto._running.clear()

    facade_src = (pathlib.Path(__file__).resolve().parents[2] / "app" / "app.py").read_text()

    from app.crypto import decrypt_pw as _dp  # noqa: F401 — the name the body needs
    from app.db import user_password as _up  # noqa: F401

    # `_run` swallows every exception into a warning log; capture it so a broken
    # import fails the suite instead of passing silently the way prod did.
    warnings = []
    infos = []
    monkeypatch.setattr(auto.log, "warning", lambda *a, **k: warnings.append(a[0] % a[1:]))
    monkeypatch.setattr(auto.log, "info", lambda *a, **k: infos.append(a[0] % a[1:]))

    def _refresh_core(netid, pw, source):
        ran.append((netid, pw, source))
        # The SUCCESS shape _refresh_core actually returns: a bare payload, not
        # a tuple. A stub that returns a tuple would hide the KeyError(0) this
        # suite is here to catch.
        return {"ok": True}

    # Any name app.py re-exports from the stubbed module has to exist on it, or
    # the facade's own `from .routes_sync import ...` trips over the same
    # missing name. Callables get a distinct stub function: blueprint
    # registration reads `view_func.__name__`, so a bare None explodes.
    reexported = {
        n.strip().rstrip(",")
        for blk in re.findall(r"from \.routes_sync import \(([^)]*)\)", facade_src)
        for n in blk.splitlines()
        if n.strip() and not n.strip().startswith("#")
    }
    stub_mod = type(sys)("app.routes_sync")  # a real module: sys.modules wants one
    for name in reexported:
        fn = (lambda n: (lambda *a, **k: None))(name)
        fn.__name__ = name
        setattr(stub_mod, name, fn)
    stub_mod._refresh_core = _refresh_core
    monkeypatch.setitem(sys.modules, "app.routes_sync", stub_mod)

    # Patch the DB seam at CALL time: auto_sync does its own function-scope
    # `from .db import user_password`, so rebinding app.db's attribute here is
    # what the body will resolve. A real round-trip ciphertext, so the decrypt
    # in the body has to actually succeed rather than fall into the re-login
    # branch.
    from app.crypto import encrypt_pw as _enc_pre
    monkeypatch.setattr(_db, "user_password",
                        lambda netid: {"password": _enc_pre("ciphertext")})

    monkeypatch.setattr(auto.threading, "Thread", _ImmediateThread)
    _FakeThread.started = []
    auto.auto_sync_kick_if_stale("ng2776")
    assert warnings == [], "kick body logged no failure"
    assert len(ran) == 1, "kick body ran the refresh (one call)"
    assert (ran[0][1] if ran else None) == "ciphertext", \
        "kick body passed the decrypted password"
    assert any("ok=True" in w for w in infos), "a successful refresh logs ok=True"
    assert warnings == [], "a successful refresh logs no failure"


def test_decrypt_pw_round_trips_a_real_ciphertext():
    # a real ciphertext round-trips, and the module the body imports it from is
    # the leaf crypto module (importing it from db is what broke prod — that
    # name never existed there).
    from app.crypto import decrypt_pw as _dp
    from app.crypto import encrypt_pw as _enc
    assert _dp(_enc("hunter2")) == "hunter2"