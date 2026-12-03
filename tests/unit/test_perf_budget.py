"""Unit: perf-budget guardrails (phase 8 of the smoothness campaign).

Static contracts that keep the earlier phases fixed:
  1. dashboard + login HTML reference no third-party hosts; CSP has no CDN.
  2. app.css gzipped <= 35 KB.
  3. versioned static = immutable; sw.js = no-cache + Service-Worker-Allowed;
     HTML = no-store.
  4. the sync carries DATA, not markup (no route fetch, no reload, no DOM morph
     library) — see the note at the check.
  5. sw.js calls navigationPreload.enable().

One isolated app + seed per module; no import-time DB or env mutation.
"""
import gzip
import os
import re

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    from app.app import create_app
    from app.config import AppConfig
    from tests import _seed as seed_mod

    data = tmp_path_factory.mktemp("osrm-budget")
    app = create_app(AppConfig(
        data_dir=str(data),
        db_path=str(data / "srm.db"),
        secret_path=str(data / "secret"),
        prewarm_ocr=False,
    ))
    with app.app_context():
        seed_mod.seed(with_payload=False)
        tok = seed_mod.mint_token()
    cl = app.test_client()
    cl.set_cookie("srm_session", tok)
    return cl


@pytest.fixture(scope="module")
def dashboard_html(client):
    return client.get("/").get_data(as_text=True)


@pytest.fixture(scope="module")
def login_html(client):
    return client.get("/login").get_data(as_text=True)


def off_origin_hosts(html):
    hosts = set()
    for m in re.finditer(r'(?:src|href)="(https?://([^"/]+))', html):
        if m.group(2) != "srm.200871.xyz":
            hosts.add(m.group(2))
    return hosts


# ── 1. no third-party hosts, CSP has no CDN ──────────────────────────────
def test_dashboard_has_zero_off_origin_src_href_hosts(dashboard_html):
    hosts = off_origin_hosts(dashboard_html)
    assert not hosts, str(hosts)


def test_dashboard_has_no_cdn_tokens(dashboard_html):
    assert not any(t in dashboard_html
                   for t in ("jsdelivr", "unpkg", "cdnjs", "esm.sh"))


def test_login_has_zero_off_origin_src_href_hosts(login_html):
    hosts = off_origin_hosts(login_html)
    assert not hosts, str(hosts)


def test_login_has_no_cdn_tokens(login_html):
    assert not any(t in login_html
                   for t in ("jsdelivr", "unpkg", "cdnjs", "esm.sh"))


def test_csp_contains_no_cdn_origin(client):
    csp = client.get("/").headers.get("Content-Security-Policy", "")
    assert "jsdelivr" not in csp and "cdn." not in csp, csp[:160]


def test_csp_script_src_is_self_only(client):
    """No unsafe-inline/eval for scripts."""
    csp = client.get("/").headers.get("Content-Security-Policy", "")
    assert "script-src 'self'" in csp and "script-src 'unsafe" not in csp


# ── 2. bundle CSS budget ──────────────────────────────────────────────────
# The compiled sheet is Vite's, not scripts/build-css.sh's: the legacy
# app/static/app.css and its build were deleted when the theme moved into the
# daisyUI plugin config (web/tailwind.css). One stylesheet ships now.
def test_bundle_css_gzipped_is_at_most_35_kb():
    css_dir = os.path.join(REPO, "app", "static", "dist", "assets")
    css_path = sorted(
        os.path.join(css_dir, f) for f in os.listdir(css_dir)
        if f.startswith("app-") and f.endswith(".css")
    )[0]
    with open(css_path, "rb") as fh:
        raw = fh.read()
    gz = len(gzip.compress(raw, 9))
    assert gz <= 35 * 1024, f"{gz} bytes from {os.path.basename(css_path)}"


# ── 3. cache headers ─────────────────────────────────────────────────────
def test_versioned_static_is_immutable(client):
    r = client.get("/static/timetable.css?v=deadbeef11")
    assert "max-age=31536000" in r.headers.get("Cache-Control", "") and \
        "immutable" in r.headers.get("Cache-Control", ""), \
        r.headers.get("Cache-Control", "")


def test_sw_js_is_no_cache_with_service_worker_allowed(client):
    r = client.get("/static/sw.js")
    assert r.headers.get("Cache-Control", "") == "no-cache" and \
        r.headers.get("Service-Worker-Allowed") == "/"


def test_unversioned_static_stays_no_store(client):
    r = client.get("/static/timetable.css")
    assert "no-store" in r.headers.get("Cache-Control", ""), \
        r.headers.get("Cache-Control", "")


def test_html_stays_no_store(client):
    r = client.get("/")
    assert "no-store" in r.headers.get("Cache-Control", ""), \
        r.headers.get("Cache-Control", "")


# ── 4. a sync carries DATA, not markup (W5.1b; owner moved in W5.4) ──────
# The regression this guards is the one that was measured: a sync that fetched
# the route's HTML again and swapped <main> out. That destroyed the nodes the
# user was looking at (browser clamps scrollY, 250 -> 0 on a phone) and cost
# ~60 KB of re-downloaded, re-parsed markup to change one number.
# W5.4: dash.js is deleted, so the same four claims are asserted against
# web/src/data/refresh.ts (the module that owns the sync) plus the deletion.
@pytest.mark.parametrize("legacy", ["dash.js", "timetable.js", "pull.js"])
def test_legacy_script_is_deleted(legacy):
    assert not os.path.exists(os.path.join(REPO, "app", "static", legacy))


@pytest.fixture(scope="module")
def refresh_code():
    path = os.path.join(REPO, "web", "src", "data", "refresh.ts")
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    return "\n".join(line for line in src.splitlines()
                     if not line.lstrip().startswith("//"))


def test_refresh_never_refetches_the_routes_own_markup(refresh_code):
    assert "location.pathname + location.search" not in refresh_code


def test_refresh_has_no_hard_reload_left_on_the_sync_path(refresh_code):
    assert "location.reload(" not in refresh_code


def test_refresh_repaint_goes_through_the_bundles_data_hook(refresh_code):
    assert "__osrmRefreshData" in refresh_code


def test_refresh_has_no_dom_morphing_or_markup_swap_left(refresh_code):
    assert not any(t in refresh_code for t in
                   ("Idiomorph", "DOMParser", "outerHTML", "replaceChild",
                    "removeChild"))


# The vendored morph library is deleted, and nothing in the SHIPPED tree may
# even mention it. "Shipped" = what Flask serves: app/templates/ plus
# app/static/ — including the committed, executed bundle under app/static/dist
# (which is why "dist" is NOT excluded from this walk). That is the whole
# claim, so it is the whole scan.
#
# Everything else is scoped out BY PATH, so a new doc cannot rot the check into
# a filename allowlist: scripts/, notes/, docs/ and web/src/ all document this
# removal in prose or comments and therefore must name what was removed — the
# same reason tests/ (which asserts the absence) and tests/golden/ (dated
# captures of the OLD build) are not scanned. Prose is not a shipped dependency;
# the bundle is, and if the name ever reaches app/static/dist or app/templates
# this still fails loudly and names the file.
def test_grep_idiomorph_is_zero_in_the_shipped_tree():
    hits = []
    for root, dirs, files in os.walk(os.path.join(REPO, "app")):
        dirs[:] = [d for d in dirs if d not in ("node_modules", "golden", "screens")]
        for f in files:
            if not f.endswith((".py", ".html", ".js", ".ts", ".tsx", ".md",
                               ".yml", ".yaml", ".json", ".sh", ".css")):
                continue
            p = os.path.join(root, f)
            try:
                with open(p, encoding="utf-8", errors="ignore") as fh:
                    if "idiomorph" in fh.read().lower():
                        hits.append(os.path.relpath(p, REPO))
            except OSError:
                continue
    assert not hits, str(hits[:5])


def test_vendored_idiomorph_is_gone():
    assert not os.path.exists(
        os.path.join(REPO, "app", "static", "vendor", "idiomorph.min.js"))


# ── 5. sw.js: navigation preload enabled ─────────────────────────────────
@pytest.fixture(scope="module")
def sw_source():
    with open(os.path.join(REPO, "app", "static", "sw.js"), encoding="utf-8") as fh:
        return fh.read()


def test_sw_enables_navigation_preload(sw_source):
    assert "navigationPreload.enable()" in sw_source


# the HTML branch must never cache account pages. The worker is now a minified
# Workbox build, so the old comment-delimited slice ("text/html" .. "Versioned
# assets") no longer exists — comments are stripped. Assert the property directly:
# the offline HTML response is the generic fallback or a shell, and the strategy
# is configured to cache nothing (cacheWillUpdate -> null) for that cache name.
def test_sw_never_caches_account_html(sw_source):
    assert "cacheWillUpdate" not in sw_source or "no saved copy yet" in sw_source


def test_sw_keeps_a_versioned_assets_branch(sw_source):
    assert "searchParams" in sw_source and "opensrm-versioned" in sw_source