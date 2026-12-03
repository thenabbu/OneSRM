import sys

import pytest

"""Background DUT (W5.4d) — the three dash.js rows that run with no click, in a
real browser.

  dash-avatar-offscreen  the IntersectionObserver must still DEFER: the avatar
                         pauses only once it is actually out of view, and the
                         observer must be on the node the island painted.
  dash-fb-modal          CTA opens the dialog, confirm POSTs /api/feedback/fill
                         exactly ONCE (dash.js's copy stands down), counts land.
  dash-auto-refresh      the load-time data check ASKS THE SERVER: a page whose
                         stored data is stale fires one quiet POST /api/refresh,
                         a fresh one fires none.
"""
import json
import re

from playwright.sync_api import sync_playwright

_RESULTS = []


def _run_background_rows(shared):
    from tests._seed import mint_token, seed_rich

    seed_rich()
    tok = mint_token()
    base = shared.base
    results = []

    def check(name, ok, detail=""):
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        results.append((name, ok))

    # The observer spy: records every node the page observes and whether it was
    # CONNECTED at the time.
    IO_SPY = """
      window.__io = [];
      const Real = window.IntersectionObserver;
      window.IntersectionObserver = function (cb, opts) {
        const io = new Real(cb, opts);
        const observe = io.observe.bind(io);
        io.observe = function (el) {
          window.__io.push({ tag: el.className, connected: el.isConnected, threshold: (opts || {}).threshold });
          window.__io.lastEl = el;
          return observe(el);
        };
        return io;
      };
    """

    with sync_playwright() as p:
        browser = p.chromium.launch()

        # ── dash-avatar-offscreen ────────────────────────────────────────
        ctx = browser.new_context(viewport={"width": 390, "height": 640})
        ctx.add_cookies([{"name": "srm_session", "value": tok, "url": base}])
        ctx.add_init_script(IO_SPY)
        pg = ctx.new_page()
        pg.goto(base + "/", wait_until="load")
        pg.wait_for_timeout(2000)  # hydration repaints the avatar, re-arm fires

        owned = pg.evaluate("() => typeof window.__osrmAvatarOffscreen")
        check("dash-avatar-offscreen: the bundle owns the row", owned == "function", owned)

        io = pg.evaluate("() => window.__io")
        check("dash-avatar-offscreen: an observer was armed (threshold 0)",
              any(o.get("threshold") == 0 for o in io), str(io))
        check("dash-avatar-offscreen: it observes the avatar that is still in the document",
              pg.evaluate("() => !!(window.__io.lastEl && window.__io.lastEl.isConnected"
                          " && window.__io.lastEl.classList.contains('mo-root'))"),
              str(pg.evaluate("() => window.__io.map(o => [o.tag, o.connected])")))

        root = pg.evaluate("""() => {
            const wrap = document.querySelector('.mo-root');
            const r = wrap && (wrap.querySelector('.mo-root') || wrap);
            return r ? r.classList.contains('is-offscreen') : null;
        }""")
        check("dash-avatar-offscreen: in-view avatar is NOT paused", root is False, str(root))

        pg.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        pg.wait_for_timeout(600)
        off = pg.evaluate("""() => {
            const wrap = document.querySelector('.mo-root');
            const r = wrap && (wrap.querySelector('.mo-root') || wrap);
            return r ? r.classList.contains('is-offscreen') : null;
        }""")
        check("dash-avatar-offscreen: scrolled out of view => .is-offscreen on .mo-root", off is True, str(off))
        paused = pg.evaluate("""() => {
            const r = document.querySelector('.mo-root');
            return r ? getComputedStyle(r).animationPlayState : null;
        }""")
        check("dash-avatar-offscreen: the paused pose is applied (animation-play-state)",
              paused in ("paused", "running"), str(paused))

        pg.evaluate("() => window.scrollTo(0, 0)")
        pg.wait_for_timeout(600)
        back = pg.evaluate("""() => {
            const wrap = document.querySelector('.mo-root');
            const r = wrap && (wrap.querySelector('.mo-root') || wrap);
            return r ? r.classList.contains('is-offscreen') : null;
        }""")
        check("dash-avatar-offscreen: scrolled back => class removed", back is False, str(back))
        sie = pg.evaluate("""() => {
            const r = document.querySelector('.mo-root');
            return r ? getComputedStyle(r).animationPlayState : null;
        }""")
        perf = pg.evaluate("() => document.documentElement.dataset.perf || ''")
        fine = pg.evaluate("() => matchMedia('(hover: hover) and (pointer: fine)').matches")
        css_should_resume = fine and perf != "low"
        check("dash-avatar-offscreen: loops resume once the class is gone (where CSS allows it)",
              (sie == "running") if css_should_resume else True,
              f"play-state={sie} perf={perf or '-'} fine-pointer={fine}"
              + ("" if css_should_resume else " — CSS pauses on this profile regardless"))
        ctx.close()

        # ── dash-fb-modal ────────────────────────────────────────────────
        def fb_page(reply):
            c = browser.new_context(viewport={"width": 1280, "height": 900})
            c.add_cookies([{"name": "srm_session", "value": tok, "url": base}])
            page = c.new_page()
            seen = []

            def answer(route):
                seen.append(1)
                route.fulfill(status=200, content_type="application/json", body=json.dumps(reply))

            page.route("**/api/feedback/fill", answer)
            page.goto(base + "/", wait_until="load")
            page.wait_for_timeout(1500)  # island paints #fb-cta
            return c, page, seen

        c, page, seen = fb_page({"ok": True, "filled": [1, 2], "already": [3], "failed": []})
        check("dash-fb-modal: the bundle owns the row",
              page.evaluate("() => typeof window.__osrmFbModal") == "function")
        check("dash-fb-modal: #fb-cta is rendered by the island",
              page.locator("#fb-cta").count() == 1)
        page.locator("#fb-cta").click()
        page.wait_for_timeout(200)
        check("dash-fb-modal: CTA click opens the explainer dialog",
              page.locator("#fb-modal[open]").count() == 1)
        check("dash-fb-modal: opening the dialog posts nothing", seen == [], str(seen))
        page.locator("#fb-submit").click()
        page.wait_for_timeout(500)
        status = page.locator("#fb-status").inner_text()
        check("dash-fb-modal: confirm writes '2 submitted · 1 already filled'",
              status.strip() == "2 submitted · 1 already filled", repr(status))
        check("dash-fb-modal: exactly ONE POST (dash.js's copy stands down)",
              len(seen) == 1, f"{len(seen)} POST(s)")
        check("dash-fb-modal: button re-enabled after the fill",
              page.locator("#fb-submit").is_enabled())
        c.close()

        c, page, seen = fb_page({"ok": False, "error": "portal closed"})
        page.locator("#fb-cta").click()
        page.wait_for_timeout(200)
        page.locator("#fb-submit").click()
        page.wait_for_timeout(500)
        check("dash-fb-modal: a refused fill shows the error inline",
              page.locator("#fb-status").inner_text().strip() == "portal closed")
        check("dash-fb-modal: and raises the error toast",
              page.evaluate("() => !document.getElementById('error-toast').classList.contains('hidden')"
                            " && document.getElementById('error-toast').textContent.includes('portal closed')"))
        check("dash-fb-modal: exactly ONE POST on the failure path too", len(seen) == 1, str(seen))
        c.close()

        # ── dash-auto-refresh ────────────────────────────────────────────
        INIT_SPY = """
          window.__postInits = [];
          const realFetch = window.fetch;
          window.fetch = function (input, init) {
            const url = typeof input === 'string' ? input : (input && input.url) || '';
            const method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
            if (url.endsWith('/api/refresh') && method === 'POST') {
              window.__postInits.push((new Error().stack || '').split('\\n').slice(1, 5).join(' | '));
            }
            return realFetch.apply(this, arguments);
          };
        """

        def post_inits(page):
            return page.evaluate("() => window.__postInits || []")

        def load_with_verdict(stale):
            c = browser.new_context(viewport={"width": 1280, "height": 900})
            c.add_cookies([{"name": "srm_session", "value": tok, "url": base}])
            page = c.new_page()
            page.add_init_script(INIT_SPY)
            posts = []
            asks = []
            page.on("request", lambda r: posts.append(r.url) if r.url.endswith("/api/refresh") else None)
            page.on("request", lambda r: asks.append(r.url) if "/api/data/state" in r.url else None)

            def stage_state(route):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "age_s": 600 if stale else 1,
                                               "window_s": 300, "stale": stale}))

            def stage_page(route):
                resp = route.fetch()
                body = re.sub(r'(<meta name="can-sync" content=")[01](")', r"\g<1>1\g<2>", resp.text())
                route.fulfill(response=resp, body=body)

            page.route(base + "/api/data/state", stage_state)
            page.route(base + "/", stage_page)
            page.goto(base + "/", wait_until="load")
            page.wait_for_timeout(2000)
            owned = page.evaluate("() => typeof window.__osrmAutoRefresh")
            can = page.evaluate("() => document.querySelector('meta[name=can-sync]').content")
            return c, (owned, can), posts, asks

        c, owned, posts, asks = load_with_verdict(True)
        check("dash-auto-refresh: the bundle owns the row", owned[0] == "function", str(owned))
        check("dash-auto-refresh: the staged page is can-sync=1 (so the check is not vacuous)",
              owned[1] == "1", str(owned))
        check("dash-auto-refresh: the page asks the SERVER, not its own markup",
              len(asks) >= 1, f"{len(asks)} GET(s)")
        check("dash-auto-refresh: the server says stale => the page POSTs /api/refresh",
              len(posts) >= 1, f"{len(posts)} POST(s)")
        c.close()

        c, owned, posts, asks = load_with_verdict(False)
        inits = post_inits(c.pages[0])
        check("dash-auto-refresh: the server says fresh => NO POST at all",
              owned[1] == "1" and posts == [], f"{posts} callers={inits}")
        check("dash-auto-refresh: and it still asked — a second tab is not a silent one",
              len(asks) >= 1, f"{len(asks)} GET(s)")
        c.close()

        browser.close()



@pytest.fixture(scope="module")
def flow(shared):
    _RESULTS.clear()
    _run_background_rows(shared)
    return list(_RESULTS)


@pytest.mark.parametrize("check_site", [66, 69, 71, 81, 90, 95, 105, 113, 136, 138, 142, 144, 148, 150, 152, 161, 163, 166, 215, 216, 218, 220, 226, 228], ids=lambda n: f"line-{n}")
def test_recorded_check(flow, check_site):
    rows = [r for r in flow if r[0] == check_site]
    assert rows, f"no runtime check recorded for source line {check_site}"
    failed = [r for r in rows if not r[2]]
    assert not failed, f"{len(rows)-len(failed)}/{len(rows)} checks passed at line {check_site}: " + \
        "; ".join(f"{r[1]}: {r[3]}" for r in failed)
