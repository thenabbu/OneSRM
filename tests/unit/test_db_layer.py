"""The app/db.py layer — request-scoped connections, atomic units, no leaks.

Contract:
  1. db() is request-scoped: one connection per request, reused inside it and
     closed by teardown, including when the handler raises. Outside a request
     it stays a caller-owned fresh connection.
  2. transaction() is the atomic unit: a failed unit rolls back alone, using a
     SAVEPOINT on the shared request connection.
  3. users upsert and attendance/marks preserve semantics stay unchanged.
"""
import os
import threading

import pytest


def open_db_fds():
    """Leak probe: open file descriptors pointing at srm.db right now."""
    n = 0
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if target.endswith("srm.db"):
            n += 1
    return n


def usage_count(D, tag):
    c = D.connect()
    try:
        return c.execute("SELECT COUNT(*) FROM usage_events WHERE event=?", (tag,)).fetchone()[0]
    finally:
        c.close()


def test_db_outside_request_is_fresh_caller_owned(app):
    import app.db as D
    c1 = D.db()
    c2 = D.db()
    try:
        assert c1 is not c2
    finally:
        c1.close()
        c2.close()


def test_caller_closes_it_fd_released(app):
    import app.db as D
    c = D.db()
    c.close()
    assert open_db_fds() == 0, f"fds={open_db_fds()}"


def test_inside_request_db_is_one_shared_connection(app):
    import app.db as D
    with app.app.test_request_context("/"):
        assert D.db() is D.db()


def test_request_connection_closed_by_teardown(app):
    import app.db as D
    base = open_db_fds()
    with app.app.test_request_context("/"):
        D.db()
    assert open_db_fds() == base, f"before={base} after={open_db_fds()}"


def test_connection_actually_open_during_request(app):
    import app.db as D
    base = open_db_fds()
    with app.app.test_request_context("/"):
        D.db()
        during = open_db_fds()
    assert during == base + 1, f"base={base} during={during}"


@pytest.fixture
def boom_app(tmp_path):
    """A fresh factory app with a route that dies mid-write."""
    import app.app as A
    from app.config import AppConfig

    data_dir = tmp_path / "boom"
    app_obj = A.create_app(AppConfig(
        data_dir=str(data_dir), db_path=str(data_dir / "srm.db"),
        secret_path=str(data_dir / "secret"), prewarm_ocr=False))

    @app_obj.route("/__db_layer_boom")
    def _db_layer_boom():
        from app.db import db
        c = db()
        c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                  ("2026-10-16", "zz9999", "boom-pending"))
        raise RuntimeError("mid-handler boom")

    return app_obj


def test_mid_handler_exception_returns_500(boom_app):
    resp = boom_app.test_client().get("/__db_layer_boom")
    assert resp.status_code == 500, str(resp.status_code)


def test_mid_handler_exception_leaks_zero_connections(boom_app):
    before = open_db_fds()
    boom_app.test_client().get("/__db_layer_boom")
    assert open_db_fds() == before, f"before={before} after={open_db_fds()}"


def test_pending_write_rolled_back_at_teardown(boom_app):
    import app.db as D
    boom_app.test_client().get("/__db_layer_boom")
    with boom_app.app_context():
        assert usage_count(D, "boom-pending") == 0


def test_failed_unit_outside_request_rolls_back(app):
    import app.db as D
    with pytest.raises(RuntimeError, match="mid-unit"):
        with D.transaction() as c:
            c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                      ("2026-10-16", "zz9999", "tx-out-fail"))
            raise RuntimeError("mid-unit")
    assert usage_count(D, "tx-out-fail") == 0


def test_failed_unit_outside_request_closes_connection(app):
    import app.db as D
    base = open_db_fds()
    with pytest.raises(RuntimeError, match="mid-unit"):
        with D.transaction():
            raise RuntimeError("mid-unit")
    assert open_db_fds() == base, f"fds={open_db_fds()}"


def test_successful_unit_outside_request_commits(app):
    import app.db as D
    with D.transaction() as c:
        c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                  ("2026-10-16", "zz9999", "tx-out-ok"))
    assert usage_count(D, "tx-out-ok") == 1


def test_successful_unit_outside_request_closes_connection(app):
    import app.db as D
    base = open_db_fds()
    with D.transaction():
        pass
    assert open_db_fds() == base, f"fds={open_db_fds()}"


def test_failed_savepoint_unit_rolls_back_alone(app):
    import app.db as D
    with app.app.test_request_context("/"):
        with pytest.raises(RuntimeError, match="mid-unit"):
            with D.transaction() as c:
                c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                          ("2026-10-16", "zz9999", "tx-sp-fail"))
                raise RuntimeError("mid-unit")
        with D.transaction() as c:
            c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                      ("2026-10-16", "zz9999", "tx-sp-ok"))
    assert usage_count(D, "tx-sp-fail") == 0


def test_later_unit_on_same_request_connection_commits(app):
    import app.db as D
    with app.app.test_request_context("/"):
        with pytest.raises(RuntimeError, match="mid-unit"):
            with D.transaction() as c:
                c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                          ("2026-10-16", "zz9999", "tx-sp-fail"))
                raise RuntimeError("mid-unit")
        with D.transaction() as c:
            c.execute("INSERT INTO usage_events(day, user, event) VALUES(?,?,?)",
                      ("2026-10-16", "zz9999", "tx-sp-ok"))
    assert usage_count(D, "tx-sp-ok") == 1


def test_request_teardown_still_closes_connection(app):
    import app.db as D
    base = open_db_fds()
    with app.app.test_request_context("/"):
        D.db()
    assert open_db_fds() == base, f"fds={open_db_fds()}"


def test_thread_inside_request_gets_own_connection(app):
    import app.db as D
    with app.app.test_request_context("/"):
        req_conn = D.db()
        seen = {}

        def _worker():
            c = D.db()
            seen["same"] = c is req_conn
            c.close()

        thread = threading.Thread(target=_worker)
        thread.start()
        thread.join()
    assert seen.get("same") is False


NETID = "zz9999"
ATT1 = {"courses": [{"code": "21CSE1", "description": "Old Course",
                     "attended": 10, "total": 12}],
        "monthly": [], "period": None, "daily_absent": {}}
ATT2 = {"courses": [{"code": "21CSE2", "description": "New Course",
                     "attended": 5, "total": 8}],
        "monthly": [], "period": None, "daily_absent": {}}


def _res(fetched, **kw):
    result = {"fetched": fetched, "data": dict(ATT1)}
    result.update(kw)
    return result


@pytest.fixture
def synced(app):
    app.persist_sync(NETID, _res(1000), password="login-pw-1")
    return app


def test_first_login_creates_users_row(synced):
    import app.db as D
    assert D.user_password(NETID) is not None


def test_stored_password_is_encrypted_not_plaintext(synced):
    import app.db as D
    row = D.user_password(NETID)
    assert synced.decrypt_pw(row["password"]) == "login-pw-1"


def test_first_login_writes_fetched_attendance(synced):
    import app.db as D
    dash = D.user_dashboard(NETID)
    assert "21CSE1" in (dash["attendance_json"] or "")


def test_refresh_preserves_stored_password(synced):
    import app.db as D
    synced.persist_sync(NETID, _res(2000, data={"courses": [], "monthly": [],
                                               "period": None, "daily_absent": {}},
                                   marks=[], subjects={}), password=None)
    assert synced.decrypt_pw(D.user_password(NETID)["password"]) == "login-pw-1"


def test_later_login_rotates_stored_password(synced):
    import app.db as D
    synced.persist_sync(NETID, _res(3000, data=ATT2), password="login-pw-2")
    assert synced.decrypt_pw(D.user_password(NETID)["password"]) == "login-pw-2"


def test_later_login_replaces_attendance(synced):
    import app.db as D
    synced.persist_sync(NETID, _res(3000, data=ATT2), password="login-pw-2")
    assert "21CSE2" in D.user_dashboard(NETID)["attendance_json"]


MANY_MARKS = [{"code": "21CSE2", "components": [{"name": "IE-1", "max": 30}]}]


@pytest.fixture
def marked(synced):
    synced.persist_sync(NETID, _res(4000, data=ATT2, marks=MANY_MARKS), password="login-pw-2")
    return synced


def test_real_marks_payload_stores(marked):
    import app.db as D
    assert '"IE-1"' in D.user_marks(NETID)["marks_json"]


def test_empty_fresh_attendance_preserves_stored(marked):
    import app.db as D
    marked.persist_sync(NETID, _res(5000, data={"courses": [], "monthly": [],
                                               "period": None, "daily_absent": {}},
                                   marks=[]), password=None)
    assert "21CSE2" in D.user_dashboard(NETID)["attendance_json"]


def test_empty_fresh_marks_preserves_stored(marked):
    import app.db as D
    marked.persist_sync(NETID, _res(5000, data={"courses": [], "monthly": [],
                                               "period": None, "daily_absent": {}},
                                   marks=[]), password=None)
    assert '"IE-1"' in D.user_marks(NETID)["marks_json"]