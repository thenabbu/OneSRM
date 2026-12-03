"""The /logout handler must clear EVERY cache, not just the current one.

Why this exists: the worker's logout route originally did
`caches.delete(CACHE_NAME)` only. The offline shells live in 'opensrm-shell'
and the assets in 'workbox-precache-*', so a logged-out device kept both and
could load the app's panels offline. "Logout leaves no trace" was false.

This reads the built worker. It is a source assertion on purpose: the runtime
behaviour needs a live server + a real browser across a process boundary, which
scripts/offline_proof.sh already covers. Keep this one cheap and always-on.
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SW = REPO / "app" / "static" / "sw.js"


@pytest.fixture(scope="module")
def worker_src():
    assert SW.exists(), f"{SW} missing — run the web build"
    return SW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def logout_body(worker_src):
    # Isolate the logout route. Minified, terser emits the comparison with the
    # literal FIRST: `P(({url:e})=>"/logout"===e.pathname, async(...)=>{...})`.
    # Requiring `pathname === '/logout'` missed it entirely, which would have
    # made every assertion below vacuously pass on an empty body.
    m = re.search(r"""['"]/logout['"]\s*===\s*\w+\.pathname(.{0,900})""", worker_src, re.S)
    assert m is not None, "worker has a /logout route"
    return m.group(1)


def test_worker_has_logout_route(logout_body):
    assert logout_body


def test_logout_clears_every_cache(logout_body):
    # The fix: it must iterate caches.keys() and delete each one.
    assert "caches.keys()" in logout_body, (
        "found only a single-cache delete — shells and precache survive logout"
    )


def test_logout_does_not_delete_only_cache_name(logout_body):
    assert not re.search(r"caches\.delete\(\s*CACHE_NAME\s*\)", logout_body), (
        "reverted to the single-cache delete"
    )


def test_offline_cache_names_exist(worker_src):
    # Positive control: the offline cache names must exist somewhere in the
    # worker, otherwise "every cache" is trivially true because there is only one.
    assert "opensrm-snap" in worker_src and "opensrm-shell" in worker_src, (
        "if the offline caches are gone the assertion above proves nothing"
    )