"""Fixtures for the browser/e2e layer.

Two server shapes, matching how the old scripts ran:

* ``shared`` — one session-scoped gunicorn on a free port, for the suites that
  used to ride ``the shared server fixture``. Every test still seeds its own
  user/data into the shared DB, exactly as the scripts did.
* per-module servers (``own_server``, ``server_factory`` and the push/editor
  fixtures below) — the self-booting DUTs. Each gets a fresh DATA_DIR, a free
  port, and a finalizer that terminates the child even when the test fails.

The suites that used to be one long script run their browser flow ONCE in a
module-scoped fixture, then expose one ``test_checks[idx]`` case per recorded
check. That is why these fixtures are module-scoped: a module fixture cannot
depend on a function-scoped server.

Nothing here starts a server, reads the app, or touches the network at import
time.
"""
from __future__ import annotations

import base64
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))


@dataclass
class Server:
    base: str
    data_dir: str
    port: int
    process: subprocess.Popen


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _reset_loaded_app(data_dir: str) -> None:
    """Rebind an already-imported app module to ``data_dir`` (no import)."""
    mod = sys.modules.get("app.app")
    if mod is None:
        return
    db_path = os.path.join(data_dir, "srm.db")
    mod.DATA_DIR = data_dir
    mod.DB_PATH = db_path
    if getattr(mod, "app", None) is not None:
        mod.app.config["DATA_DIR"] = data_dir
        mod.app.config["DB_PATH"] = db_path
        mod.app.secret_key = mod._load_secret(os.path.join(data_dir, "secret"))
    crypto = sys.modules.get("app.crypto")
    if crypto is not None:
        crypto.reset_fernet()
    state = sys.modules.get("app.state")
    if state is not None:
        limiter = getattr(state, "rate_limiter", None)
        if limiter is not None:
            for name in ("login_attempts", "ip_attempts", "preflight_last", "preflight_ip"):
                bucket = getattr(limiter, name, None)
                if hasattr(bucket, "clear"):
                    bucket.clear()
        for name in ("_portal_down_until", "_portal_fail_streak", "_portal_cooldown_until"):
            if hasattr(state, name):
                setattr(state, name, 0)
    mod.init_db()


def _wait_ready(base: str, proc: subprocess.Popen, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"gunicorn exited early with rc={proc.returncode}")
        try:
            with urllib.request.urlopen(base + "/login", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:  # noqa: BLE001 - retry until the deadline
            last = exc
        time.sleep(0.2)
    raise RuntimeError(f"gunicorn never became ready: {last}")


def start_server(data_dir, *, extra_env=None, unset_env=()) -> Server:
    """Boot one gunicorn on a free port and wait for /login to answer 200."""
    data_dir = str(data_dir)
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    gunicorn = os.path.join(os.path.dirname(sys.executable), "gunicorn")
    if not os.path.isfile(gunicorn):
        raise RuntimeError(f"missing {gunicorn} (run pytest with the repo .venv)")
    port = _free_port()
    env = os.environ.copy()
    for key in unset_env:
        env.pop(key, None)
    env.update({
        "DATA_DIR": data_dir,
        "PYTHONPATH": str(REPO),
        "OCR_PREWARM": "0",
        "LOG_LEVEL": "WARNING",
    })
    if extra_env:
        env.update({k: str(v) for k, v in extra_env.items()})
    log = tempfile.TemporaryFile(prefix="osrm-e2e-gunicorn-", suffix=".log")
    proc = subprocess.Popen(
        [gunicorn, "-w", "1", "--threads", "4", "-b", f"127.0.0.1:{port}",
         "app.app:app"],
        cwd=str(REPO), env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_ready(base, proc)
    except Exception as exc:
        log.seek(0)
        tail = log.read().decode("utf-8", "replace")[-4000:]
        proc.kill()
        proc.wait(timeout=10)
        raise RuntimeError(f"{exc}\n--- gunicorn log ---\n{tail}") from exc
    finally:
        log.close()
    return Server(base=base, data_dir=data_dir, port=port, process=proc)


def stop_server(srv: Server) -> None:
    if srv.process.poll() is not None:
        return
    srv.process.terminate()
    try:
        srv.process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        srv.process.kill()
        srv.process.wait(timeout=10)


def ephemeral_vapid():
    """A throwaway VAPID pair for the push DUT's configured server."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    priv = key.private_numbers().private_value.to_bytes(32, "big")
    pub = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    return {
        "VAPID_PUBLIC_KEY": b64(pub),
        "VAPID_PRIVATE_KEY": b64(priv),
        "VAPID_SUBJECT": "mailto:test@example.com",
        "PUSH_ENABLED": "1",
    }


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    """Override the repo-wide autouse fixture with an e2e-local scratch dir.

    Server-bound tests switch DATA_DIR to their server's dir in the server
    fixtures, which run after this one.
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("OCR_PREWARM", "0")
    monkeypatch.delenv("SCOPE_FEATURES", raising=False)
    monkeypatch.delenv("PORTAL_LOGIN", raising=False)
    _reset_loaded_app(str(data_dir))
    yield str(data_dir)


@pytest.fixture(scope="session")
def shared_server(tmp_path_factory):
    """The one gunicorn the shared-server suites used to share in CI."""
    data_dir = tmp_path_factory.mktemp("e2e-shared")
    srv = start_server(data_dir, extra_env={"SCOPE_FEATURES": "all"})
    yield srv
    stop_server(srv)


@pytest.fixture(scope="module")
def shared(shared_server):
    """Bind this module's app/seed helpers to the shared server's DB."""
    mp = pytest.MonkeyPatch()
    mp.setenv("DATA_DIR", shared_server.data_dir)
    mp.setenv("SCOPE_FEATURES", "all")
    mp.setenv("OCR_PREWARM", "0")
    _reset_loaded_app(shared_server.data_dir)
    yield shared_server
    mp.undo()


@pytest.fixture(scope="module")
def own_server(tmp_path_factory):
    """A fresh server for one module's self-booting DUT."""
    data_dir = tmp_path_factory.mktemp("e2e-own")
    mp = pytest.MonkeyPatch()
    mp.setenv("DATA_DIR", str(data_dir))
    mp.setenv("SCOPE_FEATURES", "all")
    mp.setenv("OCR_PREWARM", "0")
    _reset_loaded_app(str(data_dir))
    srv = start_server(data_dir, extra_env={"SCOPE_FEATURES": "all"})
    yield srv
    stop_server(srv)
    mp.undo()


@pytest.fixture(scope="module")
def server_factory(tmp_path_factory):
    """Start one or more per-module servers with custom env (editor/push DUTs)."""
    servers = []
    mp = pytest.MonkeyPatch()
    tmp_path = tmp_path_factory.mktemp("e2e-factory")

    def start(*, data_dir=None, env=None, unset_env=()):
        data = Path(data_dir) if data_dir is not None else tmp_path / "data"
        data.mkdir(parents=True, exist_ok=True)
        mp.setenv("DATA_DIR", str(data))
        mp.setenv("OCR_PREWARM", "0")
        if env:
            for key, value in env.items():
                mp.setenv(key, str(value))
        _reset_loaded_app(str(data))
        srv = start_server(data, extra_env=env, unset_env=unset_env)
        servers.append(srv)
        return srv

    yield start
    for srv in reversed(servers):
        stop_server(srv)
    mp.undo()


@pytest.fixture(scope="module")
def editor_servers(server_factory):
    """TIMETABLE_EDITOR=enabled and =archived, one fresh DB each."""
    env = {"SCOPE_FEATURES": "hourwise,academics,fees,profile,attendance,marks,campus"}
    enabled = server_factory(env={**env, "TIMETABLE_EDITOR": "enabled"})
    archived = server_factory(env={**env, "TIMETABLE_EDITOR": "archived"})
    return enabled, archived


@pytest.fixture(scope="module")
def push_sw(server_factory):
    """Unconfigured push server (test_push_sw)."""
    return server_factory(unset_env=("PUSH_ENABLED", "VAPID_PUBLIC_KEY",
                                     "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"))


@pytest.fixture(scope="module")
def push_ui(server_factory, tmp_path_factory):
    """Two servers over ONE data dir: configured+enabled, then env-stripped.

    The configured server goes first so its migrations land before the
    unconfigured one opens the same DB (fresh-db migration race).
    """
    data_dir = tmp_path_factory.mktemp("e2e-push") / "push-shared"
    vapid = ephemeral_vapid()
    conf = server_factory(data_dir=data_dir, env=vapid)
    unconf = server_factory(
        data_dir=data_dir,
        unset_env=("PUSH_ENABLED", "VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY",
                   "VAPID_SUBJECT"))
    # The test process signs a real pywebpush send too, so it needs the same
    # ephemeral config the configured server received.
    for key, value in vapid.items():
        os.environ[key] = value
    return conf, unconf


@pytest.fixture(scope="module")
def offline_server(server_factory):
    """Self-booting offline-routes server with the app's own feature registry."""
    from app.scope.ops import FEATURES

    return server_factory(env={"SCOPE_FEATURES": ",".join(FEATURES)})


def pytest_collection_modifyitems(items):
    """Ordinary e2e tests are local-server browser tests; live portal is opt-in."""
    for item in items:
        if item.path.name == "test_login_guide_server.py":
            # 7 REAL portal logins per run (portal caps 10/hour/IP): opt-in only.
            item.add_marker(pytest.mark.live_portal)
            continue
        if item.get_closest_marker("e2e") is None:
            item.add_marker(pytest.mark.e2e)
        if item.get_closest_marker("browser") is None:
            item.add_marker(pytest.mark.browser)