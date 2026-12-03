"""The dist entry must be served at the URL its own chunks import (P7.6).

Vite emits island chunks importing the shared entry RELATIVELY:

    import{n as e}from"./app-<hash>.js"

`theme.html` emits `<script type="module" src="{{ asset_dist('app') }}">`. If
that URL carries anything the chunk's does not, the browser holds TWO module-map
keys for ONE file and evaluates the body twice: two Preact instances, and
`mountBounded` called twice on the same mount node. Measured in a real browser,
the first call painted 8 rows and the second reconciled them away to 0 —
`[FAIL] online: island painted rows — 0 rows`.

docs/audit/p76-island-zero-rows.md has the trace. The assertion that matters is
the third one: it reads the emitted chunks and compares the specifier they use
against the URL the page is told to load.
"""
import json
import os
import re

import pytest

from app.assets_dist import _STATIC_DIR, asset_dist

DIST = os.path.join(_STATIC_DIR, "dist")
MANIFEST = os.path.join(DIST, "manifest.json")

pytestmark = pytest.mark.skipif(
    not os.path.exists(MANIFEST),
    reason="no dist/ in this checkout — nothing to check",
)


@pytest.fixture(scope="module")
def dist():
    """The built manifest, its entry file and the served entry URL."""
    with open(MANIFEST, encoding="utf-8") as fh:
        manifest = json.load(fh)
    entry = manifest.get("src/main.ts") or {}
    entry_file = entry.get("file")
    return {
        "entry": entry,
        "entry_file": entry_file,
        # manifest carries 'assets/' ; the dir listing does not
        "entry_base": os.path.basename(entry_file or ""),
        "served": asset_dist("app"),
    }


@pytest.fixture(scope="module")
def chunk_imports(dist):
    """(chunk filename, specifier) for every chunk importing the entry."""
    specs = set()
    assets = os.path.join(DIST, "assets")
    for fn in sorted(os.listdir(assets)):
        if not fn.endswith(".js") or fn == dist["entry_base"]:
            continue
        with open(os.path.join(assets, fn), encoding="utf-8") as fh:
            body = fh.read()
        for m in re.finditer(r'from"\./(%s)"' % re.escape(dist["entry_base"]), body):
            specs.add((fn, m.group(1)))
    return specs


def test_entry_url_is_the_bare_manifest_file(dist):
    assert dist["served"] == "/static/dist/" + (dist["entry_file"] or ""), (
        f"got {dist['served']!r}")


def test_entry_url_carries_no_query_string(dist):
    """A query splits the module map."""
    assert "?" not in dist["served"], dist["served"]


def test_at_least_one_chunk_imports_the_entry(chunk_imports):
    """The build shape is unchanged."""
    assert chunk_imports, "no chunk imports the entry"


def test_no_chunk_imports_the_entry_under_a_different_key(dist, chunk_imports):
    mismatched = [(fn, s) for fn, s in chunk_imports
                  if "/static/dist/assets/" + s != dist["served"]]
    assert not mismatched, (
        f"{len(mismatched)} chunk(s) e.g. {mismatched[:2]} vs served {dist['served']!r}")


def test_app_css_is_versioned(dist):
    """The stylesheet keeps its ?v= cache key."""
    css = dist["entry"].get("css") or []
    if not css:
        pytest.skip("entry declares no CSS")
    url = asset_dist("app.css")
    assert url.startswith("/static/dist/" + css[0] + "?v="), url