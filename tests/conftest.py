"""Pytest-wide isolation for OpenSRM.

Every test gets its own DATA_DIR, database and app configuration.  The app
module is imported lazily, after the per-test environment is in place, so test
collection has no database or network side effects.
"""
from __future__ import annotations

import os
import sys

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "unit: no server, no browser, no live network")
    config.addinivalue_line("markers", "integration: local database/filesystem integration")
    config.addinivalue_line("markers", "e2e: local browser end-to-end test")
    config.addinivalue_line("markers", "browser: drives Playwright")
    config.addinivalue_line("markers", "live_portal: needs the real SRM portal")
    config.addinivalue_line("markers", "slow: takes longer than the fast suite")


def pytest_collection_modifyitems(config, items):
    """Mark by directory: a correctly placed test runs with no CI edit."""
    for item in items:
        path = str(item.fspath)
        if "/tests/unit/" in path:
            item.add_marker(pytest.mark.unit)
        elif "/tests/e2e/" in path:
            item.add_marker(pytest.mark.e2e)
            item.add_marker(pytest.mark.browser)


def pytest_runtest_setup(item):
    if item.get_closest_marker("live_portal") and os.environ.get("OPENSRM_LIVE_PORTAL") != "1":
        pytest.skip("live_portal: set OPENSRM_LIVE_PORTAL=1 to run against the real SRM portal")


def _reset_loaded_app(data_dir: str) -> None:
    """Rebind the already-imported app module to this test's data dir."""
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


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    """One empty DATA_DIR per test; restore the process env afterwards."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("OCR_PREWARM", "0")
    monkeypatch.delenv("SCOPE_FEATURES", raising=False)
    monkeypatch.delenv("PORTAL_LOGIN", raising=False)
    _reset_loaded_app(str(data_dir))
    yield str(data_dir)


@pytest.fixture
def app():
    """The app module, rebound to this test's isolated DATA_DIR."""
    from app import app as app_module

    _reset_loaded_app(os.environ["DATA_DIR"])
    return app_module
