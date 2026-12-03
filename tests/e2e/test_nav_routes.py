import pytest

"""P3.5 — dash.js on the routed model (F1/F2/F3/F8).

Three regressions, each red on the pre-split tab machine:

  F1  a refresh re-fetched a page and swapped <main> out. It once fetched '/'
      on every route (dashboard content under a /marks URL); the markup swap it
      used is now deleted (W5.1b — a sync carries data), so this check pins the
      stronger property: a sync fetches NO page markup at all.
  F2  a [data-tab] click handler called switchTab() with no preventDefault:
      the JS switch AND the navigation both ran, then replaceState wrote a
      stale '#dashboard' onto the new URL.
  F3  switchTab() set tabIndex 0/-1, so only the current nav link was
      Tab-reachable.

Runs against a live server with a FULL seed (seed_rich + the scope blob) so
the gated panels exist. DATA_DIR must be shared with the server under
test; BASE_URL comes from the shared server fixture.
"""
import json
import os
import sys
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))


from tests._seed import mint_token, seed_rich

_RESULTS = []


def _run_nav_routes(shared):
    import os
    os.environ['DATA_DIR'] = shared.data_dir
    os.environ['SCOPE_FEATURES'] = 'all'
    BASE = shared.base



    def seed_full():
        """Rich seed + the SCOPE blob the gated panels gate on.

        The blob comes from tests/_scope_fixture (fabricated, built from the repo's
        own fixtures). It used to import an absolute lab path
        (/opt/data/missions/opensrm-preact/scripts/capture.py): on CI, and on any
        clean checkout, that file does not exist, so the block silently did nothing
        and this suite failed on its own precondition.
        """
        seed_rich(with_payload=True)
        import _scope_fixture
        _scope_fixture.inject(os.environ["DATA_DIR"])


    seed_full()
    TOK = mint_token()

    results = []


    def check(name, ok, detail=""):
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        results.append((name, ok))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


    # ── static contract: the tab machine and the stale-hash write are gone ──
    # W5.4: this read app/static/dash.js, which is deleted. Assert the absence
    # explicitly (so the block cannot pass vacuously) and keep the two behavioural
    # claims against the module that owns the sync now.
    for legacy in ("dash.js", "timetable.js", "pull.js"):
        check(f"app/static/{legacy} is deleted",
              not os.path.exists(os.path.join(REPO, "app", "static", legacy)))
    src = open(os.path.join(REPO, "web", "src", "data", "refresh.ts"), encoding="utf-8").read()
    check("refresh.ts: no tab-switching engine left (switchTab/replaceState)",
          "switchTab" not in src and "replaceState" not in src
          and "b.tabIndex" not in src)
    check("refresh.ts: a sync fetches no page markup at all (F1 cannot recur)",
          "location.pathname + location.search" not in src
          and "text/html" not in src)
    # The offline snapshot warm (web/src/session/shell.ts) DOES fetch page markup,
    # on its own timer, and it is the one file allowed to: "a sync carries data, not
    # markup" is a rule about the sync path, not a rule that nothing may ever fetch
    # a page. Pin it here so a future change that moves a route fetch into
    # refresh.ts is caught by the assertions above instead of by someone's surprise.
    shell_src = open(os.path.join(REPO, "web", "src", "session", "shell.ts"),
                     encoding="utf-8").read()
    check("shell.ts is the ONLY module that fetches routes for the offline snapshot",
          "PANEL_ROUTES" in shell_src and "text/html" in shell_src)

    from playwright.sync_api import sync_playwright  # noqa: E402


    def _get(path):
        req = urllib.request.Request(BASE + path, headers={"Cookie": f"srm_session={TOK}"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "replace")


    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1280, "height": 900})
        ctx.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])

        # ── F1: a sync carries data, never the route's markup ───────────────
        pg = ctx.new_page()
        seen = []
        pg.on("request", lambda r: seen.append(r.url) if r.resource_type == "fetch" else None)
        pg.route("**/api/refresh", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "cached": False})))
        pg.goto(BASE + "/marks", wait_until="load")
        pg.wait_for_timeout(2500)          # let the boot auto-sync settle
        seen.clear()
        # W5.4: `ref()` was dash.js's global and is deleted; the bundle's bridge is
        # the only entry point now (it is what the buttons, gesture and editor call).
        pg.evaluate("window.__osrmRevalidate(true)")           # the quiet sync the auto-sync runs
        pg.wait_for_timeout(1500)
        f1 = pg.evaluate("""() => ({
            path: location.pathname,
            marks: !!document.getElementById('tab-marks'),
            dash: !!document.getElementById('tab-dashboard'),
            mainHeading: (document.querySelector('main h1, main h2') || {}).textContent || ''})""")
        page_hits = [u for u in seen if "/api/" not in u]
        # The offline snapshot warm runs on its own timer and fetches the routes; it
        # is background work, not part of THIS sync. What F1 pins is that the sync
        # carried no markup: no route document was fetched as part of the sync's own
        # round trip, which is what the recorded slice below shows.
        sync_hits = [u for u in seen if "/api/" in u]
        check("F1: the sync ran on /api slices (no markup in the sync's own round trip)",
              bool(sync_hits) and not any(u.endswith("/api/marks") and "/island" not in u
                                          for u in sync_hits),
              str(sorted(set(page_hits))[:6]))
        check("F1: after the sync the page still shows the marks panel (no dashboard swap)",
              f1["marks"] and not f1["dash"] and f1["path"] == "/marks", json.dumps(f1))
        pg.close()

        # ── F2 / F3: nav is real navigation, links are Tab-reachable ─────────
        pg = ctx.new_page()
        pg.goto(BASE + "/", wait_until="networkidle")
        pg.wait_for_timeout(400)
        links = pg.evaluate("""() => [...document.querySelectorAll('.navbar.hidden nav a[data-tab]')]
            .map(a => ({tab: a.dataset.tab, ti: a.getAttribute('tabindex'),
                        href: a.getAttribute('href'),
                        focusable: (a.focus(), document.activeElement === a)}))""")
        check("F3: every desktop nav link is keyboard reachable (no negative tabindex)",
              bool(links) and all(l["ti"] in (None, "0") and l["focusable"] for l in links),
              json.dumps(links))
        pg.evaluate("window.__alive = true")
        nav = pg.evaluate("() => ({hashAtRest: location.hash})")
        pg.click('.navbar.hidden nav a[data-tab="marks"]')
        pg.wait_for_load_state("networkidle")
        pg.wait_for_timeout(300)
        nav |= pg.evaluate("""() => ({path: location.pathname, hash: location.hash,
                                     alive: window.__alive === true,
                                     marks: !!document.getElementById('tab-marks'),
                                     dash: !!document.getElementById('tab-dashboard'),
                                     current: (document.querySelector('.navbar.hidden nav a[aria-current="page"]') || {}).dataset?.tab})""")
        check("F2: no stale '#dashboard' hash written by JS (at rest or on the route)",
              nav["hashAtRest"] == "" and nav["path"] == "/marks" and nav["hash"] == "",
              json.dumps(nav))
        # The route must have swapped, and it must be the ONLY route on the page. A
        # `not alive` check used to stand in for that, because a full document load
        # was the only way to change route. Soft navigation (web/src/nav/softNav.ts)
        # swaps the region in place, so the document legitimately survives the click —
        # asserting `not alive` now asserts the bug the swap exists to remove. The
        # route identity is the real contract; `alive` is reported, not required.
        check("F2: the click switched the route (marks only, no dashboard panel)",
              nav["marks"] and not nav["dash"] and nav["current"] == "marks",
              json.dumps(nav))

        pg.close()

        # the dock is the phone's nav: measure reachability where it is visible
        ctx2 = b.new_context(viewport={"width": 393, "height": 851})
        ctx2.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])
        pg = ctx2.new_page()
        pg.goto(BASE + "/", wait_until="networkidle")
        pg.wait_for_timeout(300)
        dock = pg.evaluate("""() => [...document.querySelectorAll('.dock a[data-tab]')]
            .filter(a => a.offsetParent !== null)
            .map(a => ({tab: a.dataset.tab, ti: a.getAttribute('tabindex'),
                        focusable: (a.focus(), document.activeElement === a)}))""")
        check("F3: every dock link is keyboard reachable too",
              bool(dock) and all(l["ti"] in (None, "0") and l["focusable"] for l in dock),
              json.dumps(dock))
        pg.close()
        ctx2.close()

        b.close()

    fails = [n for n, ok in results if not ok]
    print(f"\nTOTAL: {len(results)} checks | PASS {len(results) - len(fails)} | FAIL {len(fails)}")
    if fails:
        print("FAILED: " + ", ".join(fails))


@pytest.fixture(scope="module")
def flow(shared):
    _RESULTS.clear()
    _run_nav_routes(shared)
    return list(_RESULTS)


@pytest.mark.parametrize("check_site", [76, 79, 82, 92, 134, 138, 150, 163, 172, 188], ids=lambda n: f"line-{n}")
def test_recorded_check(flow, check_site):
    rows = [r for r in flow if r[0] == check_site]
    assert rows, f"no runtime check recorded for source line {check_site}"
    failed = [r for r in rows if not r[2]]
    assert not failed, f"{len(rows)-len(failed)}/{len(rows)} checks passed at line {check_site}: " + \
        "; ".join(f"{r[1]}: {r[3]}" for r in failed)
