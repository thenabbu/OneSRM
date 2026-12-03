import pytest

"""
Pull-to-refresh DUT — smoothness campaign phase 7.

On an emulated coarse-pointer device, pulling down at the top must run the
existing refresh IN PLACE (no navigation) after ~80px; on a mouse device,
or when scrolled away from the top, the gesture must do nothing; under
prefers-reduced-motion there is no rotation and no spring.

Run:  python tests/e2e/test_pull_dut.py   (needs seeded server on DUT_BASE).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


from tests._seed import bundle_css, mint_token, seed

_RESULTS = []


def _run_pull_dut(shared):
    import os
    os.environ['DATA_DIR'] = shared.data_dir
    os.environ['SCOPE_FEATURES'] = 'all'

    seed(with_payload=False)
    TOK = mint_token()
    BASE = shared.base
    results = []

    def check(name, ok, detail=""):
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        results.append((name, ok))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    css = bundle_css()
    check("overscroll containment compiled (phase-5 pairing)",
          "overscroll-behavior-y:contain" in css)

    # synthetic touch helper — real TouchEvent objects on the document
    TOUCH = """(y0) => {
      window.__pullTap = (y1, type) => {
        const mk = (cy) => new Touch({identifier: 1, target: document.body,
                                      clientX: 200, clientY: cy});
        const t = type === 'touchend' ? mk(y1) : mk(y1);
        document.dispatchEvent(new TouchEvent(type, {
          touches: type === 'touchend' ? [] : [t],
          targetTouches: type === 'touchend' ? [] : [t],
          changedTouches: [t], bubbles: true, cancelable: true}));
      };
      window.__pullTap(y0, 'touchstart');
      return true;
    }"""

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()

        # ── coarse pointer device: the gesture works ─────────────────────
        ctx = b.new_context(viewport={"width": 393, "height": 700},
                            is_mobile=True, has_touch=True)
        ctx.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])
        pg = ctx.new_page()
        refresh_hits = {"n": 0}
        def on_refresh(route):
            import json
            import time
            refresh_hits["n"] += 1
            time.sleep(0.2)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "cached": False}))
        pg.route("**/api/refresh", on_refresh)
        pg.goto(BASE + "/", wait_until="load")
        pg.wait_for_timeout(1500)
        pg.evaluate("window.__alive = true")
        check("coarse pointer detected on the mobile context",
              pg.evaluate("matchMedia('(pointer: coarse)').matches"))

        # Baseline: the page refreshes ITSELF once on open (dash.js "auto-sync on
        # open": a seeded .sync-line has no data-ts, so it counts as stale and
        # ref(true) fires ~150ms after load). This check is about the GESTURE, so
        # measure the delta the pull causes — an absolute count measures the
        # auto-sync plus the pull and reads as a bogus double-fire.
        base_hits = refresh_hits["n"]

        pg.evaluate(TOUCH, 100)
        pg.evaluate("window.__pullTap(300, 'touchmove')")   # raw dy=200 -> eff ~162
        tr = pg.evaluate("document.body.style.transform")
        check("pull moves the content via transform", "translateY(" in tr, tr[:60])
        ind = pg.evaluate("""() => {
          const i = [...document.body.children].find(e => e.getAttribute && e.getAttribute('aria-hidden') === 'true' && e.style.borderRadius === '50%');
          return i ? {op: i.style.opacity, rot: i.style.transform} : null;
        }""")
        check("indicator tracks the pull (opacity + rotation)",
              ind is not None and ind["op"] not in ("", "0") and "rotate(" in ind["rot"],
              str(ind))

        pg.evaluate("window.__pullTap(300, 'touchend')")
        pg.wait_for_timeout(800)
        pulled = refresh_hits["n"] - base_hits
        check("release past 80px fires the existing refresh", pulled == 1,
              "" if pulled == 1 else f"delta {pulled} (pre-gesture baseline {base_hits})")
        check("the refresh never navigates (sentinel alive)",
              pg.evaluate("window.__alive === true"))
        check("body transform cleared after the gesture settles",
              pg.evaluate("document.body.style.transform") in ("", "translateY(0px)"),
              repr(pg.evaluate("document.body.style.transform")))

        # scrolled away from the top: the gesture must not start
        pg.evaluate("window.scrollTo(0, 600)")
        pg.wait_for_timeout(200)
        pg.evaluate("window.__pullTap(700, 'touchstart')")
        pg.evaluate("window.__pullTap(400, 'touchmove')")
        tr2 = pg.evaluate("document.body.style.transform")
        check("gesture ignored when not at the top", tr2 in ("", "translateY(0px)"), repr(tr2))
        pg.evaluate("window.__pullTap(400, 'touchend')")
        pg.evaluate("window.scrollTo(0, 0)")

        # ── mouse device: pull.js never activates ────────────────────────
        ctx2 = b.new_context(viewport={"width": 1366, "height": 768})
        ctx2.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])
        pg2 = ctx2.new_page()
        pg2.goto(BASE + "/", wait_until="load")
        pg2.wait_for_timeout(1200)
        check("mouse device: pointer is fine (not coarse)",
              not pg2.evaluate("matchMedia('(pointer: coarse)').matches"))
        pg2.evaluate(TOUCH, 100)
        pg2.evaluate("window.__pullTap(300, 'touchmove')")
        tr3 = pg2.evaluate("document.body.style.transform")
        check("mouse device: synthetic pull does nothing", tr3 in ("", None, "translateY(0px)"),
              repr(tr3))

        # ── reduced motion: no rotation, instant snap ────────────────────
        ctx3 = b.new_context(viewport={"width": 393, "height": 700},
                             is_mobile=True, has_touch=True)
        ctx3.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])
        pg3 = ctx3.new_page()
        pg3.emulate_media(reduced_motion="reduce")
        pg3.goto(BASE + "/", wait_until="load")
        pg3.wait_for_timeout(1200)
        pg3.evaluate(TOUCH, 100)
        pg3.evaluate("window.__pullTap(300, 'touchmove')")
        ind3 = pg3.evaluate("""() => {
          const i = [...document.body.children].find(e => e.getAttribute && e.getAttribute('aria-hidden') === 'true' && e.style.borderRadius === '50%');
          return i ? i.style.transform : null;
        }""")
        check("reduced motion: indicator translates without rotation",
              ind3 and "translateY(" in ind3 and "rotate" not in ind3, str(ind3))
        pg3.evaluate("window.__pullTap(300, 'touchend')")
        check("reduced motion: spring skipped (instant clear, no transition)",
              pg3.evaluate("document.body.style.transition") in ("", "none"),
              repr(pg3.evaluate("document.body.style.transition")))
        try:
            b.close()
        except Exception:
            pass

    fails = [n for n, ok in results if not ok]
    print(f"\nTOTAL: {len(results)} checks | PASS {len(results)-len(fails)} | FAIL {len(fails)}")
    if fails:
        print("FAILED: " + ", ".join(fails))


@pytest.fixture(scope="module")
def flow(shared):
    _RESULTS.clear()
    _run_pull_dut(shared)
    return list(_RESULTS)


@pytest.mark.parametrize("check_site", [40, 80, 93, 98, 105, 107, 109, 119, 129, 134, 151, 154], ids=lambda n: f"line-{n}")
def test_recorded_check(flow, check_site):
    rows = [r for r in flow if r[0] == check_site]
    assert rows, f"no runtime check recorded for source line {check_site}"
    failed = [r for r in rows if not r[2]]
    assert not failed, f"{len(rows)-len(failed)}/{len(rows)} checks passed at line {check_site}: " + \
        "; ".join(f"{r[1]}: {r[3]}" for r in failed)
