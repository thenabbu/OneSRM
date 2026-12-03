"""create_app factory suite — import side effects moved into the factory.

Contract (block A16 / refactor-app-factory):
  * create_app(config) with a typed AppConfig — env read once
  * data-dir + secret creation, schema migrations and OCR prewarm live inside
    create_app (OCR_PREWARM=0 opts out)
  * the module-level app keeps `gunicorn app.app:app` working
  * two create_app calls with different data dirs give isolated apps: own
    schema, own secret, and cookies live in the DB so app B refuses A's cookie
"""
import os
import sqlite3
import threading

import pytest

NETID_A = "zz9999"  # fabricated netids only — the repo is public
NETID_B = "xx0001"

EXPECTED_ROUTES = {
    "/", "/api/marks", "/api/feedback/fill", "/static/<path:filename>", "/login",
    "/api/login", "/api/refresh", "/api/login/preflight", "/api/login/progress",
    "/api/scope/status", "/api/data/state",
    "/api/timetable", "/api/timetable/history", "/marks/tag", "/internal/push/tick",
    "/healthz", "/internal/metrics", "/internal/captcha", "/api/push/status",
    "/api/push/subscribe", "/api/push/unsubscribe", "/api/push/settings",
    "/api/push/test", "/api/push/receipt", "/api/account/delete", "/logout",
    "/api/track/tab",
    "/api/attendance", "/api/fees", "/api/campus", "/api/academics",
    "/api/attendance/island", "/api/marks/island", "/api/timetable/island",
    "/api/dashboard", "/api/nav",
    "/shell/", "/shell/dashboard", "/shell/attendance", "/shell/timetable",
    "/shell/marks", "/shell/campus", "/shell/academics", "/shell/fees",
    "/shell/settings",
    "/attendance", "/timetable", "/marks", "/campus",
    "/academics", "/fees", "/settings",
}

EXPECTED_EP = {
    "/": {("index", "index")},
    "/api/marks": {("api_marks", "api_marks")},
    "/api/feedback/fill": {("api_feedback_fill", "api_feedback_fill")},
    "/static/<path:filename>": {("static_no_cache", "static_no_cache")},
    "/login": {("login", "login")},
    "/api/login": {("api_login", "api_login")},
    "/api/refresh": {("api_refresh", "api_refresh")},
    "/api/login/preflight": {("api_login_preflight", "api_login_preflight")},
    "/api/login/progress": {("api_login_progress", "api_login_progress")},
    "/api/scope/status": {("api_scope_status", "api_scope_status")},
    "/api/data/state": {("api_data_state", "api_data_state")},
    "/api/timetable": {("api_get_timetable", "api_get_timetable"),
                       ("api_save_timetable", "api_save_timetable")},
    "/api/timetable/history": {("api_timetable_history", "api_timetable_history")},
    "/marks/tag": {("marks_tag", "marks_tag")},
    "/internal/push/tick": {("push_tick", "push_tick")},
    "/healthz": {("healthz", "healthz")},
    "/internal/metrics": {("internal_metrics", "internal_metrics")},
    "/internal/captcha": {("internal_captcha_capture", "internal_captcha_capture")},
    "/api/push/status": {("push_status", "push_status")},
    "/api/push/subscribe": {("push_subscribe", "push_subscribe")},
    "/api/push/unsubscribe": {("push_unsubscribe", "push_unsubscribe")},
    "/api/push/settings": {("push_settings", "push_settings")},
    "/api/push/test": {("push_test", "push_test")},
    "/api/push/receipt": {("push_receipt", "push_receipt")},
    "/api/track/tab": {("track_tab", "track_tab")},
    "/api/attendance": {("api_attendance", "api_attendance")},
    "/api/fees": {("api_fees", "api_fees")},
    "/api/campus": {("api_campus", "api_campus")},
    "/api/academics": {("api_academics", "api_academics")},
    "/api/dashboard": {("api_dashboard", "api_dashboard")},
    "/api/nav": {("api_nav", "api_nav")},
    "/api/attendance/island": {("api_attendance_island", "api_attendance_island")},
    "/api/marks/island": {("api_marks_island", "api_marks_island")},
    "/api/timetable/island": {("api_timetable", "api_timetable")},
    "/shell/": {("shell_dashboard", "shell_dashboard")},
    "/shell/dashboard": {("shell_dashboard", "shell_dashboard")},
    "/shell/attendance": {("shell_attendance", "shell_attendance")},
    "/shell/timetable": {("shell_timetable", "shell_timetable")},
    "/shell/marks": {("shell_marks", "shell_marks")},
    "/shell/campus": {("shell_campus", "shell_campus")},
    "/shell/academics": {("shell_academics", "shell_academics")},
    "/shell/fees": {("shell_fees", "shell_fees")},
    "/shell/settings": {("shell_settings", "shell_settings")},
    "/api/account/delete": {("account_delete", "account_delete")},
    "/logout": {("logout", "logout")},
    "/attendance": {("attendance", "attendance")},
    "/timetable": {("timetable", "timetable")},
    "/marks": {("marks", "marks")},
    "/campus": {("campus", "campus")},
    "/academics": {("academics", "academics")},
    "/fees": {("fees", "fees")},
    "/settings": {("settings", "settings")},
}


def make_config(dirpath):
    from app.config import AppConfig
    return AppConfig(data_dir=dirpath,
                     db_path=os.path.join(dirpath, "srm.db"),
                     secret_path=os.path.join(dirpath, "secret"),
                     prewarm_ocr=False)


def seed_user(DB, app_obj, netid):
    """Insert a users row through the app's own db resolution."""
    import json
    with app_obj.app_context():
        with DB.transaction() as c:
            c.execute("INSERT OR REPLACE INTO users(netid, password, personal_details_json, last_fetch) "
                      "VALUES(?, 'unused-by-tests', ?, 0)",
                      (netid, json.dumps({"Student Name": netid.title()})))


def mint(A, app_obj, netid):
    with app_obj.app_context():
        return A.make_session_token(netid)


def cookie_rows(path):
    c = sqlite3.connect(path)
    try:
        return c.execute("SELECT count(*) FROM cookies").fetchone()[0]
    finally:
        c.close()


@pytest.fixture
def factory(app, tmp_path):
    """Two isolated apps built by create_app, plus their dirs."""
    import app.db as DB
    from app.migrations import _registry

    dir_a = str(tmp_path / "a")
    dir_b = str(tmp_path / "b")
    return {
        "A": app,
        "DB": DB,
        "dir_a": dir_a,
        "dir_b": dir_b,
        "a1": app.create_app(make_config(dir_a)),
        "a2": app.create_app(make_config(dir_b)),
        "max_ver": max(m["version"] for m in _registry),
    }


def test_config_from_env_snapshots_data_dir(isolated_data_dir):
    from app.config import AppConfig
    assert AppConfig.from_env().data_dir == isolated_data_dir


def test_config_from_env_honours_ocr_prewarm_zero():
    from app.config import AppConfig
    assert AppConfig.from_env().prewarm_ocr is False


def test_fresh_boot_data_dirs_created(factory):
    assert os.path.isdir(factory["dir_a"]) and os.path.isdir(factory["dir_b"])


def test_fresh_boot_per_app_secret_files(factory):
    assert os.path.isfile(os.path.join(factory["dir_a"], "secret"))
    assert os.path.isfile(os.path.join(factory["dir_b"], "secret"))


def test_fresh_boot_per_app_dbs_exist(factory):
    assert os.path.isfile(os.path.join(factory["dir_a"], "srm.db"))
    assert os.path.isfile(os.path.join(factory["dir_b"], "srm.db"))


@pytest.mark.parametrize("tag", ["a", "b"])
def test_fresh_boot_schema_migrated_to_registry_max(factory, tag):
    path = os.path.join(factory["dir_" + tag], "srm.db")
    c = sqlite3.connect(path)
    try:
        version = c.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]
    finally:
        c.close()
    assert version == factory["max_ver"], f"v{version} == v{factory['max_ver']}"


def test_isolation_distinct_flask_objects(factory):
    assert factory["a1"] is not factory["a2"]
    assert factory["a1"] is not factory["A"].app
    assert factory["a2"] is not factory["A"].app


def test_isolation_per_app_db_path_config(factory):
    assert factory["a1"].config["DB_PATH"] != factory["a2"].config["DB_PATH"]
    assert factory["a1"].config["DB_PATH"] == os.path.join(factory["dir_a"], "srm.db")


def test_isolation_per_app_secret_keys(factory):
    assert factory["a1"].secret_key != factory["a2"].secret_key


def test_factory_every_app_route_registered(factory):
    got = {r.rule for r in factory["a1"].url_map.iter_rules()}
    assert got == EXPECTED_ROUTES, \
        f"missing={sorted(EXPECTED_ROUTES - got)} extra={sorted(got - EXPECTED_ROUTES)}"


def test_factory_api_login_methods_preserved(factory):
    rule = [r for r in factory["a1"].url_map.iter_rules() if r.rule == "/api/login"][0]
    assert rule.methods == {"POST", "OPTIONS"}, str(rule.methods)


def test_factory_endpoints_unprefixed_and_views_unchanged(factory):
    got_ep = {}
    for rule in factory["a1"].url_map.iter_rules():
        view = factory["a1"].view_functions.get(rule.endpoint)
        got_ep.setdefault(rule.rule, set()).add(
            (rule.endpoint, getattr(view, "__name__", "-")))
    bad = sorted(k for k in set(got_ep) | set(EXPECTED_EP)
                 if got_ep.get(k) != EXPECTED_EP.get(k))
    assert got_ep == EXPECTED_EP, f"differs={bad[:4]}"


def test_isolation_cookie_minted_into_app_a_only(factory):
    seed_user(factory["DB"], factory["a1"], NETID_A)
    mint(factory["A"], factory["a1"], NETID_A)
    assert cookie_rows(os.path.join(factory["dir_a"], "srm.db")) == 1
    assert cookie_rows(os.path.join(factory["dir_b"], "srm.db")) == 0


def test_isolation_app_a_serves_own_user(factory):
    seed_user(factory["DB"], factory["a1"], NETID_A)
    tok = mint(factory["A"], factory["a1"], NETID_A)
    client = factory["a1"].test_client()
    client.set_cookie("srm_session", tok)
    r = client.get("/")
    assert r.status_code == 200 and NETID_A.encode() in r.data, f"status={r.status_code}"


def test_isolation_app_b_refuses_a_cookie(factory):
    seed_user(factory["DB"], factory["a1"], NETID_A)
    tok = mint(factory["A"], factory["a1"], NETID_A)
    client = factory["a2"].test_client()
    client.set_cookie("srm_session", tok)
    r = client.get("/")
    assert r.status_code == 302 and "/login" in r.headers.get("Location", ""), \
        f"status={r.status_code} loc={r.headers.get('Location')}"


def test_isolation_app_b_serves_own_user(factory):
    seed_user(factory["DB"], factory["a2"], NETID_B)
    tok = mint(factory["A"], factory["a2"], NETID_B)
    client = factory["a2"].test_client()
    client.set_cookie("srm_session", tok)
    r = client.get("/")
    assert r.status_code == 200 and NETID_B.encode() in r.data, f"status={r.status_code}"


def test_isolation_app_a_refuses_b_cookie(factory):
    seed_user(factory["DB"], factory["a2"], NETID_B)
    tok = mint(factory["A"], factory["a2"], NETID_B)
    client = factory["a1"].test_client()
    client.set_cookie("srm_session", tok)
    r = client.get("/")
    assert r.status_code == 302, f"status={r.status_code}"


def test_resolution_outside_context_uses_module_default(factory):
    assert factory["DB"]._db_path() == factory["A"].DB_PATH, factory["DB"]._db_path()


def test_resolution_inside_app_b_context(factory):
    with factory["a2"].app_context():
        assert factory["DB"]._db_path() == os.path.join(factory["dir_b"], "srm.db"), \
            factory["DB"]._db_path()


def test_module_app_healthz_serves(app):
    assert app.app.test_client().get("/healthz").status_code == 200


def test_module_app_unauth_root_gates_to_login(app):
    r = app.app.test_client().get("/")
    assert r.status_code == 302


def test_module_app_booted_module_data_dir_schema(app, isolated_data_dir):
    assert os.path.isfile(os.path.join(isolated_data_dir, "srm.db"))


def test_prewarm_opt_out_leaves_no_prewarm_thread():
    assert not any(t.name == "srm-captcha-prewarm" for t in threading.enumerate())