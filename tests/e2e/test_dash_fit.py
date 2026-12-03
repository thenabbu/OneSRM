import json
import os
import sys
from pathlib import Path

import pytest

"""DUT: the dashboard must FIT the desktop viewport (no page scrollbar) while
mobile keeps normal page flow, plus the feedback-CTA archive toggle (fb_open).

Covers two shipped behaviours (v1.19.0):
  1. lg grid = 100dvh - 94px (navbar 64 + uniform 15px edge top/bottom) with content-
     hugging row 1 + 1fr row 2: document scrollHeight == clientHeight at
     1280x900, cards stretch to fill, residue (if any) scrolls inside the card.
     The 94px constant is PINNED: grid height must equal innerH - navH -
     mainPadTop - mainPadBottom, so a navbar-height change fails here first.
     Plus the v1.20 layout contract: uniform 15px card-column edge on both
     sides (scrollbar-strip compensated) and ZERO card-body residue at the
     squeeze viewports 1920x944 / 1366x768 (widgets absorb their cell).
  2. fb_open=0 (portal's feedback service closed) -> #fb-cta AND #fb-modal
     archived from the render, Teachers list kept; fb_open=1 -> both return.
     Auto-unarchive is the flip itself: no code path, just the stored flag.

Self-booting (test_dut_official_tt pattern): fresh DATA_DIR, rich fabricated
seed, gunicorn on a free port, require_own_server guard. Run:
  PLAYWRIGHT_BROWSERS_PATH=/opt/data/cache/scratch/pw-browsers \
  .venv/bin/python tests/e2e/test_dash_fit.py
"""

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))


_RESULTS = []

# One entry per runtime check in the old script (31). The two squeeze-viewport
# checks share one call site in the loop, so this is the runtime count, not the
# static call count.
EXPECTED_CHECKS = [
    "auth (netid in title)",
    "no page scrollbar on desktop (scrollHeight <= clientHeight)",
    "grid height == innerH - padTop - padBottom (79px: fixed nav + edges)",
    "grid bottom leaves exactly the main bottom padding",
    "grid starts below the fixed navbar (= padTop)",
    "day column card fills the grid (bottom == grid bottom)",
    "bottom-row card fills the grid (uniform row bottom)",
    "zero card-body residue scroll at standard desktop data",
    "no notices widget in the day column",
    "desktop: card column 15px on BOTH sides, gap 15, navbar aligned",
    "desktop: navbar reaches both viewport edges (no reserved strip)",
    "desktop: scrollbar is an overlay (no gutter, no reserved width)",
    "desktop: navbar stays fixed over the scrolling page, bar shows on use",
    "desktop: scroll indicator retracts when idle",
    "zero card-body residue at 1920x944 (widgets absorb the cell)",
    "zero card-body residue at 1366x768 (widgets absorb the cell)",
    "sync keeps the card frame (no doubled edge)",
    "sync keeps the open tab",
    "frame survives a tab round-trip after a sync",
    "fb_open=1: Auto-fill CTA rendered",
    "fb_open=1: explainer modal rendered",
    "fb_open=0: CTA archived (absent)",
    "fb_open=0: modal archived (absent)",
    "fb_open=0: Teachers list itself stays (historical data)",
    "fb_open=0: no page-level fit regression",
    "auto-unarchive: next render brings CTA + modal back",
    "mobile keeps page flow (scrollHeight > clientHeight)",
    "mobile: content clears the fixed navbar (no overlap)",
    "mobile grid not viewport-locked (natural stacked height)",
    "mobile no horizontal overflow",
    "mobile still renders the CTA",
]


def _run_dash_fit(own_server):
    import tests._seed as seed_mod  # noqa: E402

    seed_mod.seed_rich()  # group + base user + rich payload FIRST
    token = seed_mod.mint_token()
    DATA = own_server.data_dir
    BASE = own_server.base
    fails = []
    total = [0]

    from playwright.sync_api import sync_playwright

    def check(name, ok, detail=""):
        _RESULTS.append((name, bool(ok), detail))
        total[0] += 1
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
        if not ok:
            fails.append(name)



    # A route change is now a soft swap (web/src/nav/softNav.ts): no document
    # load fires and the new panel appears a beat later. Wait for the panel
    # itself instead of sleeping, so a route click can never be read as the
    # previous route.
    ROUTE_JS = """(tab) => {
  return new Promise((resolve) => {
    const ok = () => !!document.getElementById('tab-' + tab);
    if (ok()) return resolve(true);
    const t0 = Date.now();
    const tick = () => (ok() || Date.now() - t0 > 12000) ? resolve(ok()) : setTimeout(tick, 25);
    tick();
  });
}"""

    def set_fb_open(v):
        import sqlite3
        con = sqlite3.connect(os.path.join(DATA, "srm.db"))
        con.execute("UPDATE users SET fb_open=? WHERE netid='zz9999'", (v,))
        con.commit(); con.close()


    with sync_playwright() as p:
        b = p.chromium.launch()

        # ---------------- desktop 1280x900: the dashboard must FIT ----------
        ctx = b.new_context(viewport={"width": 1280, "height": 900},
                            device_scale_factor=2, service_workers="block")
        ctx.add_cookies([{"name": "srm_session", "value": token, "url": BASE}])
        pg = ctx.new_page()
        pg.goto(BASE + "/", wait_until="networkidle")
        check("auth (netid in title)", "zz9999" in pg.title(), pg.title())

        m = pg.evaluate("""() => {
          const de = document.documentElement;
          const nav = [...document.querySelectorAll('.navbar')]
            .find(n => getComputedStyle(n).display !== 'none');
          const main = document.querySelector('main');
          const ms = getComputedStyle(main);
          const g = document.querySelector('#tab-dashboard > .grid');
          const gr = g.getBoundingClientRect();
          const cards = [...g.querySelectorAll(':scope > .card')].map(c => {
            const body = c.querySelector('.card-body');
            return {h: Math.round(c.getBoundingClientRect().height),
                    bottom: Math.round(c.getBoundingClientRect().bottom),
                    scroll: body.scrollHeight - body.clientHeight,
                    span4: c.className.includes('col-span-4')};
          });
          return {innerH: window.innerHeight, docSH: de.scrollHeight, docCH: de.clientHeight,
                  navH: Math.round(nav.getBoundingClientRect().height),
                  padT: parseFloat(ms.paddingTop), padB: parseFloat(ms.paddingBottom),
                  gridTop: Math.round(gr.top), gridBottom: Math.round(gr.bottom),
                  gridH: Math.round(gr.height), cards};
        }""")
        check("no page scrollbar on desktop (scrollHeight <= clientHeight)",
              m["docSH"] <= m["docCH"], json.dumps(m))
        # pins the 79px CSS constant. The navbar is FIXED (out of flow) since
        # v1.32.0, so its 64px lives in main's padding-top (padT=79 includes it):
        # grid must equal innerH - padTop - padBottom.
        expected = m["innerH"] - m["padT"] - m["padB"]
        check("grid height == innerH - padTop - padBottom (79px: fixed nav + edges)",
              abs(m["gridH"] - expected) <= 2,
              f"gridH={m['gridH']} expected={expected} navH={m['navH']} "
              f"padT={m['padT']} padB={m['padB']}")
        check("grid bottom leaves exactly the main bottom padding",
              abs((m["innerH"] - m["gridBottom"]) - m["padB"]) <= 2,
              f"bottom gap={m['innerH'] - m['gridBottom']} padB={m['padB']}")
        check("grid starts below the fixed navbar (= padTop)",
              abs(m["gridTop"] - m["padT"]) <= 2,
              f"gridTop={m['gridTop']} padT={m['padT']}")
        day = next((c for c in m["cards"] if c["span4"]), None)
        people = max((c for c in m["cards"] if not c["span4"]),
                     key=lambda c: c["h"], default=None)
        check("day column card fills the grid (bottom == grid bottom)",
              day is not None and abs(day["bottom"] - m["gridBottom"]) <= 2,
              f"day bottom={day and day['bottom']} gridBottom={m['gridBottom']}")
        check("bottom-row card fills the grid (uniform row bottom)",
              people is not None and abs(people["bottom"] - m["gridBottom"]) <= 2,
              f"card bottom={people and people['bottom']}")
        check("zero card-body residue scroll at standard desktop data",
              all(c["scroll"] == 0 for c in m["cards"]),
              str([(c["h"], c["scroll"]) for c in m["cards"]]))

        # no in-app release-notes feed: the day column must not carry a
        # 'Notices' widget any more — release notes live on GitHub Releases.
        check("no notices widget in the day column",
              pg.evaluate("""() => ![...document.querySelectorAll('.wlabel')]
                  .some(e => e.textContent.trim() === 'Notices')"""),
              "a release-notes widget reappeared")

        # ---- uniform edge (v1.21): no reserved scrollbar strip any more, so
        # the frame is a literal 15px on BOTH sides AND the navbar runs to the
        # viewport edges (pre-fix: cards 15/0 and the navbar 0/15 — the right
        # edge was pushed in by the reserved strip). ----
        edge = pg.evaluate("""() => {
          const g = document.querySelector('#tab-dashboard > .grid');
          const r = g.getBoundingClientRect();
          const main = document.querySelector('main');
          const nav = [...document.querySelectorAll('.navbar')]
            .find(n => getComputedStyle(n).display !== 'none');
          const nr = nav.getBoundingClientRect();
          return {left: Math.round(r.x), right: Math.round(window.innerWidth - r.right),
                  gap: getComputedStyle(g).gap,
                  padL: parseFloat(getComputedStyle(main).paddingLeft),
                  navPadL: parseFloat(getComputedStyle(nav).paddingLeft),
                  navL: Math.round(nr.x), navR: Math.round(window.innerWidth - nr.right),
                  gutter: getComputedStyle(document.documentElement).scrollbarGutter}; }""")
        check("desktop: card column 15px on BOTH sides, gap 15, navbar aligned",
              edge["left"] == edge["right"] == 15 and edge["gap"] == "15px"
              and edge["padL"] == edge["navPadL"] == edge["left"],
              json.dumps(edge))
        check("desktop: navbar reaches both viewport edges (no reserved strip)",
              edge["navL"] == 0 and edge["navR"] == 0 and edge["gutter"] == "auto",
              json.dumps(edge))

        # ---- overlay scrollbar (v1.32.0): no reserved strip, no layout width
        # spent on it, and the navbar is pinned ABOVE the content while the page
        # scrolls. Red pre-fix: gutter "stable" (15px dead strip) and a sticky
        # navbar that scrolled with the page.
        sc = pg.evaluate("""() => {
          const de = document.documentElement;
          const nav = [...document.querySelectorAll('.navbar')].find(n => getComputedStyle(n).display !== 'none');
          return {gutter: getComputedStyle(de).scrollbarGutter, width: getComputedStyle(de).scrollbarWidth,
                  navPos: getComputedStyle(nav).position, navZ: getComputedStyle(nav).zIndex}; }""")
        check("desktop: scrollbar is an overlay (no gutter, no reserved width)",
              sc["gutter"] == "auto" and sc["width"] == "auto", json.dumps(sc))
        # Order matters after a viewport change: Playwright resizes asynchronously,
        # and a soft swap starts its scroll reset when the swap lands. Resize, wait
        # for the layout to settle, click, wait for the route, and only THEN scroll —
        # scroll before the swap and the swap's own scrollTo(0, 0) undoes it.
        pg.set_viewport_size({"width": 1280, "height": 520})
        pg.wait_for_function("() => innerHeight === 520 && innerWidth === 1280", timeout=10000)
        pg.wait_for_timeout(150)
        pg.evaluate("() => [...document.querySelectorAll('[data-tab=attendance]')]"
                    ".filter(e => e.getBoundingClientRect().height > 0).pop().click()")
        pg.evaluate(ROUTE_JS, "attendance")
        pg.wait_for_function("() => document.documentElement.scrollHeight > innerHeight", timeout=10000)
        pg.evaluate("() => window.scrollTo(0, 250)")
        pg.wait_for_timeout(120)   # the scroll event fires after the call returns
        # The scroll itself must be SETTLED before measuring: after a swap the page
        # is briefly shorter (the new panel is not in yet), so scrollTo(0, 250) can
        # land at y=100 and keep moving. Wait for a stable, non-zero scrollY first.
        pg.wait_for_function("() => window.scrollY > 0", timeout=10000)
        pg.wait_for_timeout(150)
        # navCovers is RETRIED, not sampled once. elementFromPoint at the navbar
        # centre answers with whatever is on top AT THAT INSTANT, and in CI it
        # sometimes answered "not the navbar" at y=100/sh=620 with every other
        # value already correct — one sample that disagrees with itself between
        # runs. The assertion is unchanged; a real overlap keeps failing.
        slip = {"navCovers": False}
        for _ in range(20):
            slip = pg.evaluate("""() => {
              const de = document.documentElement;
              const nav = [...document.querySelectorAll('.navbar')].find(n => getComputedStyle(n).display !== 'none');
              const nr = nav.getBoundingClientRect();
              const top = document.elementFromPoint(innerWidth / 2, nr.height / 2);
              return {y: window.scrollY, sh: de.scrollHeight, ch: de.clientHeight,
                      navTop: Math.round(nr.top), navCovers: nav.contains(top) || top === nav,
                      scrolling: de.classList.contains('is-scrolling')}; }""")
            if slip["navCovers"]:
                break
            pg.wait_for_timeout(100)
        check("desktop: navbar stays fixed over the scrolling page, bar shows on use",
              slip["y"] > 0 and slip["sh"] > slip["ch"] and slip["navTop"] == 0
              and slip["navCovers"] and slip["scrolling"], json.dumps(slip))
        pg.wait_for_timeout(1500)
        check("desktop: scroll indicator retracts when idle",
              not pg.evaluate("() => document.documentElement.classList.contains('is-scrolling')"))
        pg.evaluate("() => window.scrollTo(0, 0)")
        pg.evaluate("() => [...document.querySelectorAll('[data-tab=dashboard]')]"
                    ".filter(e => e.getBoundingClientRect().height > 0).pop().click()")
        pg.set_viewport_size({"width": 1280, "height": 900})
        pg.evaluate(ROUTE_JS, "dashboard")

        # ---- widgets auto-adjust to the cell (v1.20): the two squeeze
        # viewports where the old fixed-height widgets made cards scroll while
        # their lists already scrolled internally (people card resid +26px @
        # 1920x944, +228px @ 1366x768 — this check is red without the flex
        # chain) ----
        for vw, vh in [(1920, 944), (1366, 768)]:
            pg.set_viewport_size({"width": vw, "height": vh})
            pg.wait_for_timeout(300)
            res = pg.evaluate("""() => [...document.querySelectorAll('#tab-dashboard .card-body')]
                .map(b => b.scrollHeight - b.clientHeight)""")
            check(f"zero card-body residue at {vw}x{vh} (widgets absorb the cell)",
                  all(x == 0 for x in res), str(res))
        pg.set_viewport_size({"width": 1280, "height": 900})
        pg.wait_for_timeout(300)

        # ---- a sync must not shift the card frame (v1.31.1) ----------------
        # The old markup swap left the dashboard panel offset by one extra edge
        # after a sync (card x / top gutter 15px -> 30px, and it stayed that way);
        # a data repaint cannot move the frame at all, and this check keeps it
        # that way. It still has to KEEP the page it is on.
        tab_before = pg.evaluate("() => [...document.querySelectorAll('[data-tabpanel]')]"
                                 ".map(p => p.id + ':' + p.style.display).join('|')")
        geo_before = pg.evaluate("""() => {
          const g = document.querySelector('#tab-dashboard > .grid');
          const c = g.querySelector(':scope > .card').getBoundingClientRect();
          return {x: Math.round(c.x), y: Math.round(c.y)}; }""")
        pg.evaluate("async () => { await window.__osrmRefreshData(); }")
        geo_after = pg.evaluate("""() => {
          const g = document.querySelector('#tab-dashboard > .grid');
          const c = g.querySelector(':scope > .card').getBoundingClientRect();
          return {x: Math.round(c.x), y: Math.round(c.y)}; }""")
        tab_after = pg.evaluate("() => [...document.querySelectorAll('[data-tabpanel]')]"
                                ".map(p => p.id + ':' + p.style.display).join('|')")
        check("sync keeps the card frame (no doubled edge)", geo_after == geo_before,
              f"before={geo_before} after={geo_after}")
        check("sync keeps the open tab", tab_after == tab_before,
              f"before={tab_before} after={tab_after}")
        pg.evaluate("() => [...document.querySelectorAll('[data-tab=marks]')].find(e => e.offsetParent !== null).click()")
        pg.evaluate(ROUTE_JS, "marks")
        pg.wait_for_timeout(300)
        pg.evaluate("() => [...document.querySelectorAll('[data-tab=dashboard]')].find(e => e.offsetParent !== null).click()")
        pg.evaluate(ROUTE_JS, "dashboard")
        pg.wait_for_timeout(300)
        geo_trip = pg.evaluate("""() => {
          const g = document.querySelector('#tab-dashboard > .grid');
          const c = g.querySelector(':scope > .card').getBoundingClientRect();
          return {x: Math.round(c.x), y: Math.round(c.y)}; }""")
        check("frame survives a tab round-trip after a sync", geo_trip == geo_before,
              f"before={geo_before} trip={geo_trip}")

        # ---- task 1: feedback CTA follows fb_open (render-level) ----------
        check("fb_open=1: Auto-fill CTA rendered",
              pg.locator("#fb-cta").count() == 1)
        check("fb_open=1: explainer modal rendered",
              pg.locator("#fb-modal").count() == 1)
        set_fb_open(0)
        pg.reload(wait_until="networkidle")
        check("fb_open=0: CTA archived (absent)",
              pg.locator("#fb-cta").count() == 0)
        check("fb_open=0: modal archived (absent)",
              pg.locator("#fb-modal").count() == 0)
        check("fb_open=0: Teachers list itself stays (historical data)",
              pg.locator('#tab-dashboard .wbox:has(.wlabel:text-is("Teachers"))').count() == 1)
        check("fb_open=0: no page-level fit regression",
              pg.evaluate("document.documentElement.scrollHeight <= document.documentElement.clientHeight"))
        set_fb_open(1)
        pg.reload(wait_until="networkidle")
        check("auto-unarchive: next render brings CTA + modal back",
              pg.locator("#fb-cta").count() == 1 and pg.locator("#fb-modal").count() == 1)
        ctx.close()

        # ---------------- mobile 393x851: scrolling is FINE -----------------
        ctx2 = b.new_context(viewport={"width": 393, "height": 851},
                             device_scale_factor=2.75, service_workers="block")
        ctx2.add_cookies([{"name": "srm_session", "value": token, "url": BASE}])
        pg2 = ctx2.new_page()
        pg2.goto(BASE + "/", wait_until="networkidle")
        mm = pg2.evaluate("""() => {
          const de = document.documentElement;
          const g = document.querySelector('#tab-dashboard > .grid');
          return {docSH: de.scrollHeight, docCH: de.clientHeight,
                  sw: de.scrollWidth, cw: de.clientWidth,
                  gridH: Math.round(g.getBoundingClientRect().height),
                  innerH: window.innerHeight}; }""")
        check("mobile keeps page flow (scrollHeight > clientHeight)",
              mm["docSH"] > mm["docCH"], json.dumps(mm))
        # v1.32.0 made both navbars fixed: main must clear it on the phone too,
        # or the bar eats the first 64px of every panel's controls (it covered
        # the Attendance view toggle — test_att_dut's first click timed out).
        gap = pg2.evaluate("""() => {
          const nav = [...document.querySelectorAll('.navbar')].find(n => getComputedStyle(n).display !== 'none');
          const first = document.querySelector('#tab-dashboard > .grid > .card').getBoundingClientRect();
          return {navBottom: Math.round(nav.getBoundingClientRect().bottom),
                  cardTop: Math.round(first.top)}; }""")
        check("mobile: content clears the fixed navbar (no overlap)",
              gap["cardTop"] - gap["navBottom"] >= 8, json.dumps(gap))
        check("mobile grid not viewport-locked (natural stacked height)",
              mm["gridH"] > mm["innerH"], f"gridH={mm['gridH']}")
        check("mobile no horizontal overflow",
              mm["sw"] <= mm["cw"], f"sw={mm['sw']} cw={mm['cw']}")
        check("mobile still renders the CTA", pg2.locator("#fb-cta").count() == 1)
        ctx2.close()
        b.close()

    print(f"\n{total[0] - len(fails)}/{total[0]} passed" if not fails else f"\nFAILED ({len(fails)}/{total[0]}): {fails}")


@pytest.fixture(scope="module")
def flow(own_server):
    _RESULTS.clear()
    _run_dash_fit(own_server)
    results = list(_RESULTS)
    assert len(results) == len(EXPECTED_CHECKS), (
        f"recorded {len(results)} checks, expected {len(EXPECTED_CHECKS)}")
    return results


@pytest.mark.parametrize("idx", range(len(EXPECTED_CHECKS)))
def test_checks(flow, idx):
    name, ok, detail = flow[idx]
    assert name == EXPECTED_CHECKS[idx], (
        f"check #{idx} is {name!r}, expected {EXPECTED_CHECKS[idx]!r}")
    assert ok, f"{name}" + (f" — {detail}" if detail else "")
