"""scripts/canary_sync.sh end-to-end against a self-booting local server whose
portal fetch is stubbed (no network, no logins, ONE sync per run).

Arms covered:
  zz9999  full stub payload   -> exit 0, payload lands in the DB, cookie dropped
  zz9996  no user row         -> non-zero, reason "no stored creds"
  zz9997  stub returns empty  -> non-zero, reason "attendance empty after sync"
  zz9998  mint prints a banner line before the token -> still one real sync
The cookie row must be gone after EVERY run (the script's EXIT trap).

The server boots once per module; each check below is a pytest test over the
captured run, so the canary itself executes once per arm, not once per assert.
"""
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _free_port():
    """A port the OS says is free RIGHT NOW.

    Binding to port 0 makes the kernel pick an unused ephemeral port, so there
    is nothing to race against: nobody else can be holding it at the instant
    it is chosen, and the ephemeral range is not what the DUT harness uses.
    """
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cookies(A, netid):
    c = A.db()
    n = c.execute("SELECT COUNT(*) FROM cookies WHERE netid=?", (netid,)).fetchone()[0]
    c.close()
    return n


@pytest.fixture(scope="module")
def _runs(tmp_path_factory):
    """Boot the stubbed server once and execute every canary arm."""
    tmp = str(tmp_path_factory.mktemp("osrm-canary"))
    # A minimal env: a leaked SCOPE_FEATURES/PORTAL_LOGIN/... from another
    # module must not change what this canary proves. Only process plumbing.
    base_env = {k: os.environ[k] for k in
                ("PATH", "HOME", "LANG", "LC_ALL", "PYTHONPATH", "VIRTUAL_ENV", "TMPDIR")
                if k in os.environ}
    env = dict(base_env, DATA_DIR=tmp, OCR_PREWARM="0",
               SYNC_MIN_INTERVAL_S="600", LOG_LEVEL="WARNING")
    old = {k: os.environ.get(k) for k in ("DATA_DIR", "SYNC_MIN_INTERVAL_S")}
    os.environ["DATA_DIR"] = tmp
    os.environ["SYNC_MIN_INTERVAL_S"] = "600"
    try:
        from app import app as A

        A.DATA_DIR = tmp
        A.DB_PATH = os.path.join(tmp, "srm.db")
        A.app.config["DATA_DIR"] = tmp
        A.app.config["DB_PATH"] = A.DB_PATH
        A.app.secret_key = A._load_secret(os.path.join(tmp, "secret"))
        # encrypt_pw() uses the cached cipher; without this it still holds the
        # PREVIOUS test's key and the canary subprocess (correctly reading
        # tmp/fernet.key) reports "stored credentials unreadable".
        from app import crypto as _crypto
        _crypto.reset_fernet()
        A.init_db()

        # ── seed: two users with stored (empty) data + encrypted password,
        #    one with none ──
        c = A.db()
        empty = json.dumps({"courses": [], "monthly": [], "period": None,
                            "daily_absent": {}})
        for netid in ("zz9999", "zz9997", "zz9998"):
            c.execute("INSERT INTO users(netid, password, attendance_json, marks_json) "
                      "VALUES(?,?,?,?)",
                      (netid, A.encrypt_pw("pw"), empty, "[]"))
        c.commit()
        c.close()

        gun = os.path.join(os.path.dirname(sys.executable), "gunicorn")
        assert os.path.exists(gun), f"no gunicorn next to {sys.executable}"
        log_path = os.path.join(tmp, "gunicorn.log")

        def _spawn():
            """Start gunicorn, retrying if the port was taken between probe and bind."""
            for attempt in range(3):
                port = _free_port()
                proc = subprocess.Popen(
                    [gun, "-w", "1", "--threads", "4", "-b", f"127.0.0.1:{port}",
                     "tests._canary_stub_app:app"],
                    cwd=REPO, env=env,
                    stdout=open(log_path, "w"), stderr=subprocess.STDOUT,
                    start_new_session=True)
                time.sleep(1.5)          # bind happens in the first moments
                if proc.poll() is None:
                    return proc, port
            raise AssertionError("gunicorn could not bind a port in 3 attempts")

        srv, port = _spawn()
        base = f"http://127.0.0.1:{port}"
        up = False
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if srv.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/login", timeout=2) as r:
                    up = (r.status == 200)
            except Exception:
                pass
            if up:
                break
            time.sleep(0.3)
        if not up:
            try:
                logtxt = open(log_path).read()[-2000:]
            except OSError:
                logtxt = ""
            os.killpg(os.getpgid(srv.pid), signal.SIGKILL)
            raise AssertionError(f"server never came up (rc={srv.poll()})\n{logtxt}")

        noisy = os.path.join(tmp, "mint_noisy.sh")
        noise = (
            "** ONNX RUNTIME STDOUT NOISE — the exact line CI feeds canary_sync.sh **\n"
            "The mint's own process boots this app, so its OCR prewarm makes\n"
            "onnxruntime write a device_discovery RUNNER warning to STDOUT. On the\n"
            "bare-metal CI runner that line carries real ESC (0x1b) bytes from the\n"
            "runner's colouring. Replaying the shape pins it instead of waiting\n"
            "for the race to lose.\n")
        with open(noisy, "w") as f:
            f.write("#!/bin/sh\n")
            f.write("printf '%s\\n' " + shlex.quote(noise) + "\n")
            f.write(f'{sys.executable} {REPO}/scripts/canary_cookie.py mint "$1"\n')
        os.chmod(noisy, 0o755)

        def run_canary(netid, mint=None):
            run_env = dict(
                env, DATA_DIR=tmp, CANARY_BASE=base,
                CANARY_MINT=mint or f"{sys.executable} {REPO}/scripts/canary_cookie.py mint",
                CANARY_CHECK=f"{sys.executable} {REPO}/scripts/canary_cookie.py check",
                CANARY_DROP=f"{sys.executable} {REPO}/scripts/canary_cookie.py drop")
            p = subprocess.run(
                ["bash", os.path.join(REPO, "scripts", "canary_sync.sh"), netid],
                cwd=REPO, env=run_env, capture_output=True, text=True, timeout=280)
            return {"rc": p.returncode, "out": p.stdout, "err": p.stderr}

        out = {}
        try:
            # ── success arm ──
            out["success"] = run_canary("zz9999")
            c = A.db()
            row = c.execute("SELECT attendance_json, marks_json FROM users "
                            "WHERE netid='zz9999'").fetchone()
            c.close()
            out["success_db"] = (json.loads(row[0]), json.loads(row[1]))
            out["success_cookies"] = _cookies(A, "zz9999")

            # ── cache-window arm: zz9999 just synced, so the window serves
            #    this run from cache — the canary must FAIL loudly (no portal
            #    contact) instead of reporting sync=1 ──
            out["cached"] = run_canary("zz9999")
            out["cached_cookies"] = _cookies(A, "zz9999")

            # ── no stored creds arm ──
            out["nouser"] = run_canary("zz9996")
            out["nouser_cookies"] = _cookies(A, "zz9996")

            # ── empty-parse arm (sync ok, data empty -> canary must still fail) ──
            out["empty"] = run_canary("zz9997")
            out["empty_cookies"] = _cookies(A, "zz9997")

            # ── noisy mint stdout arm: `head -n1` took the mint's FIRST line
            #    as the token; the token is the 64-hex line, not line 1 ──
            out["noisy"] = run_canary("zz9998", mint=noisy)
            out["noisy_cookies"] = _cookies(A, "zz9998")
        finally:
            os.killpg(os.getpgid(srv.pid), signal.SIGTERM)
            end = time.monotonic() + 10
            while srv.poll() is None and time.monotonic() < end:
                time.sleep(0.2)
            if srv.poll() is None:
                os.killpg(os.getpgid(srv.pid), signal.SIGKILL)
            # port must actually be free again (lingering worker = false teardown)
            for _ in range(20):
                s = socket.socket()
                try:
                    s.bind(("127.0.0.1", port))
                    s.close()
                    break
                except OSError:
                    s.close()
                    time.sleep(0.3)
        return out
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_success_run_exits_zero(_runs):
    p = _runs["success"]
    assert p["rc"] == 0, f"rc={p['rc']} stdout={p['out']} stderr={p['err']}"


def test_success_run_reports_the_one_sync(_runs):
    p = _runs["success"]
    assert "canary: OK" in p["out"] and "sync=1" in p["out"], p["out"] + p["err"]


def test_stub_payload_landed_in_db(_runs):
    att, marks = _runs["success_db"]
    assert att["courses"][0]["code"] == "TEST101" and marks[0]["code"] == "TEST101", \
        f"att={att} marks={marks}"


def test_cookie_deleted_after_success(_runs):
    assert _runs["success_cookies"] == 0, _runs["success_cookies"]


def test_cached_answer_run_exits_non_zero(_runs):
    p = _runs["cached"]
    assert p["rc"] != 0, f"rc={p['rc']} stdout={p['out']} stderr={p['err']}"


def test_cached_answer_run_states_no_portal_contact(_runs):
    p = _runs["cached"]
    assert "SYNC_MIN_INTERVAL_S cache" in p["err"], f"stdout={p['out']} stderr={p['err']}"


def test_cookie_deleted_after_cached_failure(_runs):
    assert _runs["cached_cookies"] == 0, _runs["cached_cookies"]


def test_no_user_run_exits_non_zero(_runs):
    p = _runs["nouser"]
    assert p["rc"] != 0, f"rc={p['rc']} stdout={p['out']} stderr={p['err']}"


def test_no_user_run_states_the_reason(_runs):
    p = _runs["nouser"]
    assert "no stored creds" in p["err"], f"stdout={p['out']} stderr={p['err']}"


def test_cookie_deleted_after_failure(_runs):
    assert _runs["nouser_cookies"] == 0, _runs["nouser_cookies"]


def test_empty_parse_run_exits_non_zero(_runs):
    p = _runs["empty"]
    assert p["rc"] != 0, f"rc={p['rc']} stdout={p['out']} stderr={p['err']}"


def test_empty_parse_run_states_the_reason(_runs):
    p = _runs["empty"]
    assert "attendance empty" in p["err"], f"stdout={p['out']} stderr={p['err']}"


def test_cookie_deleted_after_empty_parse_failure(_runs):
    assert _runs["empty_cookies"] == 0, _runs["empty_cookies"]


def test_noisy_mint_run_still_syncs(_runs):
    p = _runs["noisy"]
    assert p["rc"] == 0 and "canary: OK" in p["out"], \
        f"rc={p['rc']} stdout={p['out']} stderr={p['err']}"


def test_cookie_deleted_after_noisy_mint_run(_runs):
    assert _runs["noisy_cookies"] == 0, _runs["noisy_cookies"]