"""db() connection policy — busy timeout + SQLITE_JOURNAL_MODE knob.

Under gunicorn gthread concurrent requests share one SQLite file. This pins:
  1. every connection waits up to 10s for a lock
  2. a 6s held write lock no longer fails a second writer (the raw 5s default
     still fails — the defect baseline)
  3. thread stress: writers on usage_events + readers on cookies, no errors
  4. SQLITE_JOURNAL_MODE: default delete, wal -> WAL + synchronous=NORMAL,
     flip back works, invalid value falls back to delete
"""
import os
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def hold_lock(db_file, acquired, hold_s, tag):
    c = sqlite3.connect(db_file, timeout=5)
    try:
        c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                  ("2026-10-15", "zz9999", tag))
        acquired.set()
        time.sleep(hold_s)
        c.commit()
    finally:
        c.close()


def _guarded_write_during_hold(app):
    """Run the guarded writer against a 6s lock hold; return elapsed seconds."""
    acquired = threading.Event()
    holder = threading.Thread(target=hold_lock, args=(app.DB_PATH, acquired, 6, "hold"))
    holder.start()
    try:
        assert acquired.wait(10), "lock holder never acquired the write lock"
        started = time.monotonic()
        conn = app.db()
        try:
            conn.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                         ("2026-10-15", "zz9999", "writer"))
            conn.commit()
        finally:
            conn.close()
        return time.monotonic() - started
    finally:
        holder.join()


def test_db_constant_is_10s(app):
    from app.app import SQLITE_TIMEOUT_SECS
    assert SQLITE_TIMEOUT_SECS == 10, str(SQLITE_TIMEOUT_SECS)


def test_db_busy_timeout_is_10000ms(app):
    conn = app.db()
    try:
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        conn.close()
    assert timeout == 10000, str(timeout)


def test_push_store_busy_timeout_is_10000ms(app):
    import app.push_store as push_store
    conn = push_store.get_conn()
    try:
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        conn.close()
    assert timeout == 10000, str(timeout)


def test_second_writer_succeeds_against_6s_lock_hold(app):
    _guarded_write_during_hold(app)


def test_second_writer_waited_past_old_5s_default(app):
    waited = _guarded_write_during_hold(app)
    assert waited > 5, f"waited {waited:.2f}s"


def test_raw_5s_writer_still_fails_against_same_hold(app):
    acquired = threading.Event()
    holder = threading.Thread(target=hold_lock, args=(app.DB_PATH, acquired, 6, "hold2"))
    holder.start()
    try:
        assert acquired.wait(10), "lock holder never acquired the write lock"
        with pytest.raises(sqlite3.OperationalError) as excinfo:
            raw = sqlite3.connect(app.DB_PATH, timeout=5)
            try:
                raw.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                            ("2026-10-15", "xx0001", "raw"))
                raw.commit()
            finally:
                raw.close()
        assert "locked" in str(excinfo.value), repr(excinfo.value)
    finally:
        holder.join()


def _stress(app):
    errors = []
    nwr, nrd, ins, sel = 6, 4, 12, 40

    def writer(i):
        try:
            conn = app.db()
            try:
                for n in range(ins):
                    conn.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                                 ("2026-10-15", "zz9999", f"stress-{i}-{n}"))
                    conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            errors.append(("writer", i, repr(exc)))

    def reader(i):
        try:
            conn = app.db()
            try:
                for _ in range(sel):
                    conn.execute("SELECT COUNT(*) FROM cookies").fetchone()
            finally:
                conn.close()
        except Exception as exc:
            errors.append(("reader", i, repr(exc)))

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(nwr)] + \
              [threading.Thread(target=reader, args=(i,)) for i in range(nrd)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors, nwr * ins


def test_thread_stress_zero_locked_errors(app):
    errors, _ = _stress(app)
    locked = [err for err in errors if "locked" in err[2]]
    assert not locked, str(locked[:3])


def test_thread_stress_zero_other_errors(app):
    errors, _ = _stress(app)
    assert not errors, str(errors[:3])


def test_all_stress_writes_committed(app):
    _, expected = _stress(app)
    conn = app.db()
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM usage_events WHERE event LIKE 'stress-%'").fetchone()[0]
    finally:
        conn.close()
    assert count == expected, str(count)


def child_pragmas(data_dir, journal_env):
    """Boot the app in a child process with the given env; return PRAGMAs."""
    env = dict(os.environ)
    env["DATA_DIR"] = data_dir
    env["OCR_PREWARM"] = "0"
    if journal_env is None:
        env.pop("SQLITE_JOURNAL_MODE", None)
    else:
        env["SQLITE_JOURNAL_MODE"] = journal_env
    code = (
        "import sys; sys.path.insert(0, " + repr(REPO) + ");"
        "import app.app as A;"
        "c = A.db();"
        "print(c.execute('PRAGMA journal_mode').fetchone()[0],"
        "      c.execute('PRAGMA synchronous').fetchone()[0])"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env,
                         capture_output=True, text=True, timeout=120)
    line = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ""
    return line, out.returncode


def test_default_boot_journal_delete_synchronous_full(tmp_path):
    line, rc = child_pragmas(str(tmp_path / "default"), None)
    assert rc == 0 and line == "delete 2", f"rc={rc} line={line!r}"


def test_env_wal_journal_and_synchronous_normal(tmp_path):
    line, rc = child_pragmas(str(tmp_path / "wal"), "wal")
    assert rc == 0 and line == "wal 1", f"rc={rc} line={line!r}"


def test_flip_back_unset_env_returns_wal_file_to_delete(tmp_path):
    data_dir = str(tmp_path / "flip")
    child_pragmas(data_dir, "wal")  # journal_mode persists in the file
    line, rc = child_pragmas(data_dir, None)
    assert rc == 0 and line == "delete 2", f"rc={rc} line={line!r}"


def test_invalid_env_value_falls_back_to_delete(tmp_path):
    line, rc = child_pragmas(str(tmp_path / "bogus"), "bogus-mode")
    assert rc == 0 and line == "delete 2", f"rc={rc} line={line!r}"