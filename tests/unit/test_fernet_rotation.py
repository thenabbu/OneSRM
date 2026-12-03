"""Fernet key rotation contract: FERNET_KEYS env + scripts/rotate_fernet_key.py.

Phases (fabricated keys, generated in-process, never committed):
file mode, MultiFernet, rotation, script dry-run/refusal/apply/idempotence,
and no key material or plaintext in output.
"""
import os
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet, MultiFernet

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "rotate_fernet_key.py")
K_OLD, K_NEW, K_WRONG = (Fernet.generate_key() for _ in range(3))


@pytest.fixture
def rot(app, monkeypatch):
    monkeypatch.delenv("FERNET_KEYS", raising=False)
    app._fernet = None
    outputs = []

    def use_keys(*keys):
        monkeypatch.setenv("FERNET_KEYS", ",".join(k.decode() for k in keys))
        app._fernet = None

    def use_file_mode():
        monkeypatch.delenv("FERNET_KEYS", raising=False)
        app._fernet = None

    def run_script(*args):
        p = subprocess.run([sys.executable, SCRIPT, *args],
                           capture_output=True, text=True, cwd=ROOT)
        out = p.stdout + p.stderr
        outputs.append(out)
        return p.returncode, out

    return type("Rot", (), locals())


def _can(f, blob):
    try:
        f.decrypt(blob.encode())
        return True
    except Exception:
        return False


def _put_user(app, netid, pw, key=None):
    blob = (Fernet(key) if key else app.get_fernet()).encrypt(pw.encode()).decode()
    c = app.db()
    c.execute("INSERT OR REPLACE INTO users(netid, password) VALUES(?, ?)", (netid, blob))
    c.commit()
    c.close()
    return blob


def _get_blob(app, netid):
    c = app.db()
    row = c.execute("SELECT password FROM users WHERE netid=?", (netid,)).fetchone()
    c.close()
    return row["password"] if row else None


def _diag(got, want):
    if got == want:
        return ""
    return "unreadable (empty)" if got == "" else "value mismatch"


def test_file_mode_unchanged(rot):
    rot.use_file_mode()
    f1 = rot.app.get_fernet()
    assert type(f1) is Fernet and not isinstance(f1, MultiFernet), repr(type(f1))
    kpath = os.path.join(rot.app.DATA_DIR, "fernet.key")
    assert os.path.exists(kpath)
    assert (os.stat(kpath).st_mode & 0o777) == 0o600, oct(os.stat(kpath).st_mode & 0o777)
    file_key = open(kpath, "rb").read()
    blob_f = _put_user(rot.app, "zz9991", "file-mode-pw")
    got = rot.app.decrypt_pw(blob_f)
    assert got == "file-mode-pw", _diag(got, "file-mode-pw")
    rc, out = rot.run_script()
    assert rc == 0, out[-300:]
    assert "to re-encrypt: 0" in out, out
    assert "key source: DATA_DIR/fernet.key (1 key)" in out, out
    assert _get_blob(rot.app, "zz9991") == blob_f


def test_env_mode_and_rotation_point(rot):
    rot.use_keys(K_OLD)
    assert isinstance(rot.app.get_fernet(), MultiFernet)
    blob_old = _put_user(rot.app, "zz9992", "old-key-pw")
    got = rot.app.decrypt_pw(blob_old)
    assert got == "old-key-pw", _diag(got, "old-key-pw")
    rot.use_keys(K_NEW, K_OLD)
    got = rot.app.decrypt_pw(blob_old)
    assert got == "old-key-pw", _diag(got, "old-key-pw")
    blob_new = _put_user(rot.app, "zz9993", "new-key-pw")
    assert _can(Fernet(K_NEW), blob_new), blob_new[:20]
    assert not _can(Fernet(K_OLD), blob_new), blob_new[:20]
    rot.use_keys(K_WRONG)
    got = rot.app.decrypt_pw(blob_old)
    assert got == "", _diag(got, "")
    rot.use_keys(b"not-a-fernet-key")
    try:
        rot.app.get_fernet()
        got = ""
    except RuntimeError as e:
        got = str(e)
    assert "FERNET_KEYS" in got, got
    assert "not-a-fernet-key" not in got, got


def test_script_mixed_rows_and_no_leaks(rot):
    rot.use_file_mode()
    f = rot.app.get_fernet()
    kpath = os.path.join(rot.app.DATA_DIR, "fernet.key")
    open(kpath, "rb").read()
    blob_f = _put_user(rot.app, "zz9991", "file-mode-pw")
    rot.use_keys(K_OLD)
    blob_old = _put_user(rot.app, "zz9992", "old-key-pw")
    rot.use_keys(K_NEW, K_OLD)
    blob_new = _put_user(rot.app, "zz9993", "new-key-pw")
    rc, out = rot.run_script()
    assert rc == 1, "rc=%d" % rc
    assert "unreadable: 1" in out, out
    assert "to re-encrypt: 1" in out and "already under primary: 1" in out, out
    assert "--skip-unreadable" in out, out
    assert _get_blob(rot.app, "zz9991") == blob_f
    rc, out = rot.run_script("--apply")
    assert rc == 1, "rc=%d" % rc
    assert _get_blob(rot.app, "zz9992") == blob_old
    rc, out = rot.run_script("--apply", "--skip-unreadable")
    assert rc == 0, "rc=%d %s" % (rc, out[-300:])
    b = _get_blob(rot.app, "zz9992")
    assert _can(Fernet(K_NEW), b) and not _can(Fernet(K_OLD), b)
    got = rot.app.decrypt_pw(_get_blob(rot.app, "zz9992"))
    assert got == "old-key-pw", _diag(got, "old-key-pw")
    assert _get_blob(rot.app, "zz9993") == blob_new
    assert _get_blob(rot.app, "zz9991") == blob_f
    assert "verified: 2/3 rows decrypt" in out, out
    assert "skipped: 1 unreadable row(s) left untouched" in out, out
    rc, out = rot.run_script()
    assert "to re-encrypt: 0" in out, out
    assert f is not None


def test_clean_apply_and_output_hygiene(rot):
    rot.use_keys(K_NEW, K_OLD)
    _put_user(rot.app, "zz9994", "mixed-pw", key=K_OLD)
    rc, out = rot.run_script()
    assert rc == 0, "rc=%d %s" % (rc, out[-300:])
    assert "to re-encrypt: 1" in out, out
    assert _can(Fernet(K_OLD), _get_blob(rot.app, "zz9994"))
    rc, out = rot.run_script("--apply")
    assert rc == 0, "rc=%d %s" % (rc, out[-300:])
    b = _get_blob(rot.app, "zz9994")
    assert _can(Fernet(K_NEW), b) and not _can(Fernet(K_OLD), b)
    assert "committed in one transaction" in out, out
    rc, out = rot.run_script()
    assert "to re-encrypt: 0" in out, out
    for k in (K_OLD, K_NEW, K_WRONG):
        assert not any(k.decode() in o for o in rot.outputs), "key material leaked"
    assert not any("mixed-pw" in o for o in rot.outputs), "plaintext leaked"
    assert not any("zz999" in o for o in rot.outputs), "netid leaked"
