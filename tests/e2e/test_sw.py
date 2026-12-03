import sys

import pytest

"""SW registration DUT: the PWA registers from the CSP-fixed external login.js,
the Service-Worker-Allowed header, precache holds the built entry bundle, and
no CSP violations.

Needs a local seeded gunicorn sharing DATA_DIR (the ``shared`` fixture).
"""
import json

from playwright.sync_api import sync_playwright

from tests._seed import mint_token, seed

_RESULTS = []


def _run_sw_registration(shared):
    seed(with_payload=False)
    tok = mint_token()
    base = shared.base
    results, console_msgs = [], []

    def check(name, ok, detail=""):
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        results.append((name, ok, detail))

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        page = ctx.new_page()
        page.on("console", lambda m: console_msgs.append(f"{m.type}: {m.text}"))

        # 1) /login: registration comes from external login.js (no inline script)
        page.goto(f"{base}/login", wait_until="networkidle")
        page.wait_for_timeout(2500)
        reg = page.evaluate("""async () => {
            const r = await navigator.serviceWorker.getRegistration();
            return r ? {scope: r.scope, active: !!r.active, installing: !!r.installing} : null;
        }""")
        check("registration exists on /login", reg is not None, json.dumps(reg))
        if reg:
            check("scope is app root", reg["scope"] == base + "/", reg["scope"])
            check("worker active/ installing", reg["active"] or reg["installing"])

        # 2) reload -> SW controls the page (clients.claim)
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(1500)
        controlled = page.evaluate("() => !!navigator.serviceWorker.controller")
        check("page controlled by SW after reload", controlled)

        # 3) the INSTALL really precached the built bundle.
        keys = page.evaluate("() => caches.keys()")
        precache = next((k for k in keys if k.startswith("workbox-precache")), None)
        entries = page.evaluate(
            """async (name) => { const c = await caches.open(name);
                return (await c.keys()).map(r => new URL(r.url).pathname); }""",
            precache) if precache else []
        entry = [e for e in entries
                 if e.startswith("/static/dist/assets/app-") and e.endswith(".js")]
        check("workbox precache holds the built entry bundle",
              bool(precache) and bool(entry),
              f"{precache}: {len(entries)} urls, entry={entry}")

        # 4) dashboard path: registration also present via dash.js
        ctx.add_cookies([{"name": "srm_session", "value": tok, "url": base}])
        page.goto(f"{base}/", wait_until="networkidle")
        page.wait_for_timeout(2000)
        reg2 = page.evaluate("""async () => {
            const r = await navigator.serviceWorker.getRegistration();
            return r ? r.scope : null;
        }""")
        check("dashboard registers/keeps SW too", reg2 == base + "/", str(reg2))

        # 5) no CSP violations in console (inline script removed)
        csp = [m for m in console_msgs if "Content Security Policy" in m]
        check("zero CSP violations", len(csp) == 0, "; ".join(csp[:2]))

        b.close()



@pytest.fixture(scope="module")
def flow(shared):
    _RESULTS.clear()
    _run_sw_registration(shared)
    return list(_RESULTS)


@pytest.mark.parametrize("check_site", [43, 45, 46, 52, 63, 75, 79], ids=lambda n: f"line-{n}")
def test_recorded_check(flow, check_site):
    rows = [r for r in flow if r[0] == check_site]
    assert rows, f"no runtime check recorded for source line {check_site}"
    failed = [r for r in rows if not r[2]]
    assert not failed, f"{len(rows)-len(failed)}/{len(rows)} checks passed at line {check_site}: " + \
        "; ".join(f"{r[1]}: {r[3]}" for r in failed)
