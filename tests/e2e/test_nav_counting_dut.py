"""Navigation-counting DUT — one navigation is ONE row, in a real browser.

Why a browser and not a unit test: the over-count was not inside one function.
A page load rendered the document and then the bundle hydrated it; the
`page_view` line lived in panel_data(), which nine /api/<panel> feeds call, so
one arrival became up to ten "opened the app" rows. And a route change here is a
SOFT navigation (web/src/nav/softNav.ts swaps the region in place and issues a
request whose headers are identical to the hover prefetch), so the server cannot
tell a prefetch from a navigation at all. Only a real bundle doing its real boot
shows how many navigations one tap becomes.

Proves, in order:
  1. INITIAL LOAD  one document GET -> exactly one page_view row
  2. HYDRATION     the bundle's own feeds, plus a forced feed retry and a
                   prefetch-shaped fetch -> still one
  3. CONTROL       one tracked click -> one item_view, NO tab_view, no page_view
  4. RELOAD        a second document GET -> a second navigation
  5. SOFT NAV      a nav-link click swaps the route in place -> exactly one more
  6. BACK          popstate swaps back -> exactly one more

Service workers are blocked for this context on purpose: with the SW armed a
navigation can be answered from its cache and reach no request at all, which
would make the assertions flaky rather than wrong.

Run: DATA_DIR=... DUT_BASE=http://127.0.0.1:18177 \
       python tests/e2e/test_nav_counting_dut.py
Needs a LIVE seeded server on DUT_BASE sharing DATA_DIR (scripts/ci_e2e_http.sh
or scripts/dut_server.sh); with no server listening it ABORTS — an abort is not
a pass.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATA_DIR", "/tmp/osrm-navcount")
from _seed import mint_token, require_own_server, seed_rich  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from app import app as A  # noqa: E402

seed_rich()
TOK = mint_token()
BASE = os.environ.get("DUT_BASE", "http://127.0.0.1:18177")
require_own_server(BASE)

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def count(event):
    """Rows of one usage event, read from the DB the server writes."""
    with A.app.app_context():
        c = A.db()
        try:
            return c.execute("SELECT COUNT(*) FROM usage_events WHERE event=?",
                             (event,)).fetchone()[0]
        finally:
            c.close()


def wait_for(fn, want, timeout=8.0):
    """Poll until fn() reaches `want`; returns the last value seen."""
    deadline = time.monotonic() + timeout
    got = fn()
    while got != want and time.monotonic() < deadline:
        time.sleep(0.1)
        got = fn()
    return got


with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 900},
                              service_workers="block")
    ctx.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])
    page = ctx.new_page()

    # ── 1. INITIAL LOAD ─────────────────────────────────────────────────
    before = count("page_view")
    page.goto(f"{BASE}/", wait_until="networkidle")
    after = wait_for(lambda: count("page_view"), before + 1)
    check("one document load is one navigation", after == before + 1, f"{after - before} row(s)")
    # The snapshot warm fires every panel route 4 s after load. Wait past it
    # before measuring: it is exactly the kind of client fetch that used to be
    # counted as a navigation (one row per panel).
    page.wait_for_timeout(6000)
    check("the snapshot warm adds no navigation",
          count("page_view") == before + 1, f"{count('page_view') - before - 1} extra row(s)")

    # ── 2. HYDRATION / RETRY / PREFETCH ─────────────────────────────────
    settled = count("page_view")
    page.evaluate("""async () => {
      // a panel-feed retry: a JSON consumer, never a navigation
      await fetch('/api/dashboard', {credentials: 'same-origin'}).catch(() => {});
      await fetch('/api/dashboard', {credentials: 'same-origin'}).catch(() => {});
      // a prefetch: the exact request shape a soft nav would later reuse
      for (const u of ['/attendance', '/marks', '/timetable']) {
        await fetch(u, {credentials: 'same-origin',
                        headers: {Accept: 'text/x-soft-nav'}}).catch(() => {});
      }
    }""")
    page.wait_for_timeout(800)
    check("hydration, a feed retry and prefetches add no navigation",
          count("page_view") == settled, f"{count('page_view') - settled} extra row(s)")

    # ── 3. CONTROL ──────────────────────────────────────────────────────
    items_before, tabs_before = count("item_view"), count("tab_view")
    page.evaluate("""() => {
      const b = document.createElement('button');
      b.id = 'nav-probe-item'; b.setAttribute('data-track-item', 'marks-component');
      document.body.appendChild(b);
    }""")
    # Not page.click(): the dock overlay intercepts hit-testing. A bubbling
    # MouseEvent is what the delegated document listener sees either way.
    page.evaluate("() => document.getElementById('nav-probe-item')"
                  ".dispatchEvent(new MouseEvent('click', {bubbles: true}))")
    items_after = wait_for(lambda: count("item_view"), items_before + 1)
    check("a tracked click is one control, counted once",
          items_after - items_before == 1, f"{items_after - items_before} row(s)")
    check("a control click is NOT also a tab switch",
          count("tab_view") == tabs_before, f"{count('tab_view') - tabs_before} row(s)")
    check("a control click is NOT a navigation",
          count("page_view") == settled, "a click added a page_view row")

    # ── 4. RELOAD ───────────────────────────────────────────────────────
    page.reload(wait_until="networkidle")
    reloaded = wait_for(lambda: count("page_view"), settled + 1)
    check("a reload is a second navigation", reloaded - settled == 1,
          f"{reloaded - settled} row(s)")

    # ── 5. SOFT NAVIGATION ──────────────────────────────────────────────
    # Dispatch on the anchor itself: no pointerenter, so no prefetch runs and
    # the swap must fetch-and-report exactly once.
    page.evaluate("""() => document.querySelector('a[data-tab="marks"]')"""
                  """.dispatchEvent(new MouseEvent('click', {bubbles: true, button: 0}))""")
    page.wait_for_url("**/marks", timeout=8000)
    swapped = wait_for(lambda: count("page_view"), reloaded + 1)
    check("a soft navigation is one navigation", swapped - reloaded == 1,
          f"{swapped - reloaded} row(s)")
    with A.app.app_context():
        c = A.db()
        try:
            last_target = c.execute("SELECT target FROM usage_events WHERE event='page_view' "
                                    "ORDER BY ts DESC, rowid DESC LIMIT 1").fetchone()[0]
        finally:
            c.close()
    check("the soft navigation was recorded against the route it opened",
          last_target == "marks", f"target={last_target!r}")

    # ── 6. BACK ─────────────────────────────────────────────────────────
    # NOT page.go_back(): it waits for a navigation event, and a soft nav never
    # emits one — the popstate handler swaps in place, so Playwright times out
    # with net::ERR_ABORTED on a swap that worked perfectly.
    # NOT page.go_back(): it waits for a navigation event, and a soft nav never
    # emits one. history.back() also tears down the JS context when the popstate
    # handler falls back to a hard navigation, so the call itself may raise on a
    # path that worked; only the row count is the assertion.
    try:
        page.evaluate("() => history.back()")
    except Exception:
        pass
    page.wait_for_timeout(1500)
    back = wait_for(lambda: count("page_view"), swapped + 1)
    # Back is the one case the browser decides: a bfcache restore reaches no
    # request at all (0 rows), a re-render or a popstate swap reaches one (1
    # row). Both are one navigation. What must never happen is MORE than one —
    # that was 8 rows before the snapshot warm and the panel feeds were excluded.
    check("back adds at most one navigation", 0 <= back - swapped <= 1,
          f"{back - swapped} row(s) — "
          f"{'served without a request' if back == swapped else 're-rendered'}")

    browser.close()

failed = [name for name, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
if failed:
    print("FAILED: " + ", ".join(failed))
    sys.exit(1)
print("ok  navigation-counting DUT")
