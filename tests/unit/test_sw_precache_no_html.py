"""W7.5-1 — no HTML is precached, plus the worker's two source invariants.

W7.5-1: the workbox precache manifest must hold no page markup. The rule is
"page markup never sits in a cache", so the test is wider than ``*.html``: a
precached ``/`` or ``/dashboard`` is page markup too, and extension-less entries
are exactly how a route would sneak in. The offline path serves
``/shell/<panel>`` instead, which is rendered with every personal value blanked.

Two invariants pinned here because each is one edit away from being lost and
neither shows up as a red browser run:
  * the ``push`` handler still exists (W7.5-5),
  * ``skipWaiting()`` is guarded by ``registration.active === null`` (W7.3c) —
    unconditional skipWaiting swaps JS under a live page. This is also the
    source-level half of W7.5-3: it is what makes the browser leg measure the
    cache rather than the swap's own forced reload.
"""
import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SW = REPO / "app" / "static" / "sw.js"

# Terser may emit either operand order; both sides optional-space.
GUARD = re.compile(
    r"(?:null\s*===?\s*self\.registration\.active"
    r"|self\.registration\.active\s*===?\s*null)\s*&&\s*self\.skipWaiting\(\)")
UNGUARDED = re.compile(r'addEventListener\("install",\s*\(\)\s*=>\s*\{?\s*self\.skipWaiting\(\)')


def manifest(src):
    """The injected Workbox manifest array, as JSON.

    The built worker is minified, so ``precacheAndRoute`` is not spelled out
    (measured: ``L().precache(e)``). Anchor on the data instead and bracket-
    match it — that survives any re-minification.
    """
    start = src.find('[{"revision"')
    if start < 0:
        raise AssertionError("no injected precache manifest found in sw.js")
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "[":
            depth += 1
        elif src[i] == "]":
            depth -= 1
            if depth == 0:
                return json.loads(src[start:i + 1])
    raise AssertionError("the precache manifest array is unbalanced")


@pytest.fixture(scope="module")
def sw_source():
    if not SW.exists():
        pytest.fail(f"{SW} missing — run `node workbox-config.js`")
    return SW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def precache_urls(sw_source):
    urls = [e["url"] for e in manifest(sw_source)]
    assert urls, "precache manifest is empty"
    return urls


def test_no_page_markup_is_precached(precache_urls):
    markup = [u for u in precache_urls if Path(u).suffix in ("", ".html", ".htm")]
    assert not markup, f"page markup is precached: {markup}"


def test_positive_control_app_entry_is_precached(precache_urls):
    entry = [u for u in precache_urls
             if re.match(r"/static/dist/assets/app-[\w-]+\.js$", u)]
    assert entry, "positive control missing: no app-*.js in the precache"


def test_worker_keeps_its_push_handler(sw_source):
    assert 'addEventListener("push"' in sw_source, (
        "the worker has lost its push handler (W7.5-5)")


def test_skip_waiting_is_guarded_to_a_first_install(sw_source):
    assert not UNGUARDED.search(sw_source) and GUARD.search(sw_source), (
        "skipWaiting() is not guarded to a first install (W7.3c)")