
import sys

import pytest

"""XSS e2e DUT: DB payload must render inert in a real Chromium (positive
control included — fails if the timetable block stops rendering).

Local seeded gunicorn via the ``shared`` fixture; no portal contact.
"""
from playwright.sync_api import sync_playwright

from tests._seed import mint_token, seed

# Scripts whose content the browser can actually run: no type, or a JS type.
# Anything else (application/json island props, ld+json, text/template) is data,
# never code — counting it as "an injected script element" is a false positive.
_EXEC_SCAN = """
(() => {
  const JS = new Set(['', 'text/javascript', 'application/javascript', 'module']);
  return Array.from(document.scripts)
    .filter(s => JS.has((s.type || '').trim().toLowerCase()))
    .filter(s => s.textContent.includes('__xss2')).length;
})()
"""

_RESULTS = []


def _run_xss_payload_inert(shared):
    seed(with_payload=True)
    token = mint_token()
    base = shared.base
    dialogs, js_errors, csp = [], [], []

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.add_cookies([{"name": "srm_session", "value": token, "url": base}])
        page = ctx.new_page()
        page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
        page.on("pageerror", lambda e: js_errors.append(str(e)))
        page.on("console", lambda m: csp.append(m.text)
                if "Content Security Policy" in m.text else None)
        # P3.1: the seeded XSS payload lives in timetable_slots, which now
        # render on /timetable (the dashboard no longer carries the panel).
        page.goto(f"{base}/timetable", wait_until="networkidle")
        page.wait_for_timeout(800)

        checks = {
            "no dialogs fired":            not dialogs,
            "no __xss (onerror)":          page.evaluate("window.__xss") is None,
            "no __xss2 (script tag)":      page.evaluate("window.__xss2") is None,
            "no raw <img src=x> element":  page.evaluate(
                "document.querySelectorAll('img[src=x]').length") == 0,
            # Only scripts that can EXECUTE count as injected. The island props ride
            # an inert <script type="application/json"> block; safeguarding its
            # contents is the emitter's job (island '<' -> \u003c), not this scan's.
            "no injected script element":  page.evaluate(_EXEC_SCAN) == 0,
            "raw payload not in HTML":     not page.evaluate(
                "document.body.innerHTML.includes('<img src=x onerror')"),
            "escaped payload IS rendered": page.evaluate(
                "document.body.innerHTML.includes('&lt;img src=x onerror')"),
            "no CSP violations":           not any("Content Security Policy" in c for c in csp),
            "no page JS errors":           not js_errors,
        }
        b.close()

    for name, ok in checks.items():
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(ok), ""))


@pytest.fixture(scope="module")
def flow(shared):
    _RESULTS.clear()
    _run_xss_payload_inert(shared)
    return list(_RESULTS)


@pytest.mark.parametrize("check_site", ["xss"], ids=lambda n: n)
def test_recorded_check(flow, check_site):
    rows = [r for r in flow if r[0] != ""]
    assert rows, f"no runtime check recorded for source line {check_site}"
    failed = [r for r in rows if not r[2]]
    assert not failed, f"{len(rows)-len(failed)}/{len(rows)} checks passed at line {check_site}: " + \
        "; ".join(f"{r[1]}: {r[3]}" for r in failed)
