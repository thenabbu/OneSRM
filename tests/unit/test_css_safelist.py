"""Unit: class tokens that only exist AFTER render must exist in the
compiled app.css. Tailwind's scanner reads source files, so families
assembled in Jinja (home.html LAYOUT loop -> col-span / row-span /
grid-cols / max-h cap) or Python (_BAND_BAR -> progress band) live in
app/static/safelist/classes.html (DESIGN §2.6 / §10.16). If LAYOUT or
_BAND_BAR gains a value nobody safelists, THIS suite fails — the render
proves what actually ships.

Also pins the wiring: the rendered page links the COMPILED stylesheet the
browser actually downloads and runs no CDN origin (DESIGN §10.16 rule 1). Since
the preact migration that sheet is the Vite bundle (web/tailwind.css is a verbatim
mirror of app/static/src.css plus `@source ./src`, i.e. a superset), and the
legacy /static/app.css is deliberately NOT linked a second time — two copies of
the same 27 KB-gz sheet on every route. The token assertions below therefore read
the sheet the page names, not a fixed filename.

One isolated app + seed per module; no import-time DB or env mutation.
"""
import os
import re

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """A fully seeded app: every LAYOUT card + band bar must render."""
    from app.app import create_app
    from app.config import AppConfig
    from tests import _seed as seed_mod

    data = tmp_path_factory.mktemp("osrm-csssync")
    app = create_app(AppConfig(
        data_dir=str(data),
        db_path=str(data / "srm.db"),
        secret_path=str(data / "secret"),
        prewarm_ocr=False,
    ))
    with app.app_context():
        seed_mod.seed_rich()
        tok = seed_mod.mint_token()
    cl = app.test_client()
    cl.set_cookie("srm_session", tok)
    return cl


@pytest.fixture(scope="module")
def page(client):
    """The routes that carry the dynamic tokens, rendered once.

    P3.1: the panels are separate routes now, so the dynamic tokens that used to
    all live on "/" are spread across them. Scan the routes that render them:
    "/" carries the LAYOUT grid spans, "/attendance" the progress bands.
    """
    resp = client.get("/")
    html = resp.get_data(as_text=True)
    for route in ("/attendance", "/marks"):
        html += "\n" + client.get(route).get_data(as_text=True)
    return resp, html


@pytest.fixture(scope="module")
def linked(page):
    _resp, html = page
    found = re.findall(r'href="(/static/dist/assets/app-[A-Za-z0-9_-]+\.css)[^"]*"', html)
    return found


@pytest.fixture(scope="module")
def css_flat(linked):
    css_path = os.path.join(REPO, "app", "static", linked[0][len("/static/"):]) \
        if linked else os.path.join(REPO, "app", "static", "dist", "assets")
    assert os.path.isfile(css_path), css_path
    with open(css_path, encoding="utf-8") as fh:
        css = fh.read()
    # CSS escapes selector metachars (lg:col-span-8 -> lg\:col-span-8) and
    # digit-leading names with a hex escape (.2xl\:grid-cols-3 -> .\32 xl\:...):
    # resolve both before the flat comparison, or a `2xl:` token can never match.
    flat = re.sub(r"\\([0-9a-fA-F]{1,6})\s?", lambda m: chr(int(m.group(1), 16)), css)
    return flat.replace("\\", "")


@pytest.fixture(scope="module")
def tokens(page):
    _resp, html = page
    families = ("col-span", "row-span", "grid-cols", "progress-", "max-h-")
    found = set()
    for m in re.finditer(r'class="([^"]*)"', html):
        for tok in m.group(1).split():
            if any(f in tok for f in families):
                found.add(tok)
    return found


def test_dashboard_rendered(page):
    resp, html = page
    assert resp.status_code == 200 and "zz9999" in html, (
        f"status={resp.status_code}")


def test_the_compiled_bundle_stylesheet_is_linked(page, linked):
    _resp, html = page
    assert len(set(linked)) == 1 and len(linked) == 3, (
        [line for line in html.splitlines() if ".css" in line][:2])


def test_the_legacy_app_css_is_not_linked_as_well(page):
    """One copy, not two."""
    _resp, html = page
    assert "app.css?v=" not in html, (
        [line for line in html.splitlines() if "app.css" in line][:1])


def test_no_cdn_origin_in_rendered_page(page):
    _resp, html = page
    assert "jsdelivr" not in html


def test_linked_stylesheet_exists_on_disk(linked):
    css_path = os.path.join(REPO, "app", "static", linked[0][len("/static/"):]) \
        if linked else os.path.join(REPO, "app", "static", "dist", "assets")
    assert os.path.isfile(css_path), css_path


@pytest.mark.parametrize("must", [
    "lg:col-span-8",
    "lg:row-span-2",
    "lg:max-h-[calc((100dvh-94px)*0.65)]",
    "sm:grid-cols-2",
])
def test_rendered_dynamic_value_is_present(must, page, tokens):
    """Non-vacuous: the seed must render the known dynamic values at all."""
    _resp, html = page
    assert must in tokens or must in html.split(), f"tokens={sorted(tokens)}"


def test_rendered_a_progress_band(tokens):
    assert any(t.startswith("progress-") for t in tokens), (
        sorted(t for t in tokens if t.startswith("progress-")))


def test_all_dynamic_tokens_exist_in_the_linked_stylesheet(tokens, css_flat):
    missing = sorted(t for t in tokens if t not in css_flat)
    assert not missing, f"missing={missing}"


def test_safelist_file_committed():
    """The future-agent discovery point."""
    assert os.path.isfile(
        os.path.join(REPO, "app", "static", "safelist", "classes.html"))


# ── W5.4: classes the BUNDLE writes at runtime ────────────────────────────
# These used to reach app.css only because app/static/dash.js and timetable.js
# spelled the same literals; both files are deleted. They stay safelisted and
# pinned here: W7.3b added `@source "../../web/src"` to both CSS entries, but a
# safelist entry is what keeps a *runtime-interpolated* class (one the scanner
# cannot see as a literal) alive, so dropping one is still a silent regression.
# Web/src literal classes are covered by scripts/check_css_classes.py.
RUNTIME = ("alert-warning", "rounded-none", "text-success", "animate-spin",
           "ml-1", "last:border-b-0", "space-y-0.5")


def test_all_runtime_written_classes_exist_in_the_linked_stylesheet(css_flat):
    rt_missing = [t for t in RUNTIME if t not in css_flat]
    assert not rt_missing, f"missing={rt_missing}"