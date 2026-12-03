"""Accessibility flow: axe-core audit of every route + a keyboard walk.

Converted from ``tests/e2e/a11y.py``. No argv, no ``sys.exit``, no server: the
caller passes the base URL and session token, and every check is recorded as
``(source_line, name, passed, detail)`` for the pytest wrapper to assert.

axe-core is injected from a vendored copy of the npm package (no CDN — the app's
CSP is `script-src 'self'` and this must run under the same rules a user does).

Severity policy — the audit fails on:
  - critical and serious violations, always
  - moderate violations of `color-contrast`, because contrast is the one thing
    the design work here has repeatedly got wrong and regressed
Everything else is reported but not fatal, so the gate stays honest instead of
becoming a list of things nobody will fix.
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AXE_CANDIDATES = [
    os.path.join(REPO, "app", "static", "vendor", "axe.min.js"),
    os.path.join(REPO, "web", "node_modules", "axe-core", "axe.min.js"),
]

ROUTES = [
    ("/", "dashboard"),
    ("/attendance", "attendance"),
    ("/timetable", "timetable"),
    ("/marks", "marks"),
    ("/campus", "campus"),
    ("/academics", "academics"),
    ("/fees", "fees"),
    ("/settings", "settings"),
]

FATAL_IMPACT = {"critical", "serious"}
FATAL_RULES = {
    "color-contrast",
    # Landmark rules are BEST-PRACTICE in axe, so the wcag-only tag filter never
    # reports them — which is how "landmarks/names" was in the plan yet absent
    # from this audit. Named explicitly so they are gated, not merely run.
    "landmark-one-main",
    "landmark-unique",
    "region",
}

# Uncaught page errors are as fatal as a violation: a route that throws while
# serving an accessible-looking DOM is still a broken route.
TAGS = ["wcag2a", "wcag2aa", "wcag21aa", "best-practice"]

# Keyboard leg. 12 stops is more than every route's chrome (skip target, 5 nav
# links, dock, main controls) so a trap or a dead end shows up as a repeat.
TAB_STOPS = 12
MIN_STOPS = 5

_RESULTS = []

# One predicate for both the keyboard walk and its positive control, so the
# control proves the same code path the assertions trust.
FOCUS_JS = """() => {
    const el = document.activeElement;
    if (!el || el === document.body) return {tag: 'body'};
    const cs = getComputedStyle(el);
    const ring = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0)
              || (cs.boxShadow && cs.boxShadow !== 'none');
    const text = (el.innerText || el.getAttribute('aria-label')
                  || el.getAttribute('title') || el.getAttribute('alt') || '')
                 .trim().replace(/\\s+/g, ' ').slice(0, 24);
    return {tag: el.tagName.toLowerCase(), text: text, visible: !!ring};
}"""


def tab_walk(page, stops):
    """Press Tab `stops` times and report what took focus each time."""
    out = []
    for _ in range(stops):
        page.keyboard.press("Tab")
        out.append(page.evaluate(FOCUS_JS))
    return out


def find_axe():
    for p in AXE_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def run(base, token):
    """Audit every route and return the recorded checks."""
    _RESULTS.clear()

    def check(name, ok, detail=""):
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")

    axe_path = find_axe()
    if not axe_path:
        # Fail loudly. A silent skip is the exact defect this mission keeps
        # finding: an assertion that never runs looks identical to one that passes.
        check(
            "axe-core not found; tried: " + ", ".join(AXE_CANDIDATES)
            + " (install: cd web && pnpm add -D axe-core)", False)
        return list(_RESULTS)
    print(f"axe-core: {axe_path}")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            ctx = browser.new_context()
            if token:
                ctx.add_cookies([{"name": "srm_session", "value": token, "url": base}])

            total = 0
            for path, name in ROUTES:
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)[:140]))
                try:
                    resp = page.goto(base + path, wait_until="domcontentloaded", timeout=45_000)
                    page.wait_for_timeout(1200)
                    if resp and resp.status >= 400:
                        check(f"{name}: HTTP {resp.status} (route may be scope-gated off)", False)
                        page.close()
                        continue
                    # Inject from a same-origin URL, not inline. The app's CSP is
                    # `script-src 'self'` and add_script_tag(content=...) counts as
                    # inline — it threw on all 9 routes. Serving the vendored file
                    # over /static/ makes the audit obey the same policy a user does.
                    page.add_script_tag(url="/static/vendor/axe.min.js")
                    page.wait_for_function("() => typeof axe !== 'undefined'", timeout=15_000)
                    res = page.evaluate(
                        """async () => await axe.run(document, {
                            runOnly: {type: 'tag', values: %s},
                            resultTypes: ['violations'],
                        })""" % TAGS
                    )
                except Exception as e:
                    check(f"{name}: threw {str(e).splitlines()[0][:110]}", False)
                    page.close()
                    continue

                viol = res.get("violations", [])
                fatal = [
                    v for v in viol
                    if v.get("impact") in FATAL_IMPACT or v.get("id") in FATAL_RULES
                ]
                total += len(fatal)
                if fatal:
                    for v in fatal:
                        nodes = v.get("nodes", [])
                        # The selector, not just the count: "1 node" sends nobody to
                        # the file. It is the first thing a fixer needs.
                        tgt = ", ".join(
                            str(n.get("target", ["?"])[0]) for n in nodes[:2]
                        ) or "-"
                        check(
                            f"{name}: {v['id']} ({v.get('impact')}) — {len(nodes)} "
                            f"node(s) {tgt}: {v.get('help', '')[:60]}", False
                        )
                else:
                    check(f"{name}: no critical/serious violations ({len(viol)} advisory)", True)

                # ── keyboard navigation + visible focus ───────────────────────
                # axe cannot see either: it scores markup, not a live tab order, and
                # it has no rule for "the ring is visible". These are the two
                # behaviours the plan names that a markup audit structurally misses.
                if name == "dashboard":
                    # Positive control for the ring detector. An element with the
                    # indicator stripped MUST be flagged, else "every stop is
                    # visible" is a sentence about nothing (R-115).
                    page.evaluate(
                        """() => {
                            const a = document.createElement('a');
                            a.id = 'focus-probe'; a.href = '#';
                            a.tabIndex = 0; a.textContent = 'probe';
                            a.style.cssText = 'outline:none!important;'
                                            + 'box-shadow:none!important';
                            document.body.appendChild(a);
                            a.focus();
                        }"""
                    )
                    probe = page.evaluate(FOCUS_JS)
                    page.evaluate("() => document.getElementById('focus-probe').remove()")
                    if probe.get("tag") == "a" and probe.get("visible") is False:
                        check("control: the focus detector flags a stripped indicator", True)
                    else:
                        check(f"control failed — stripped-indicator probe read as {probe}", False)

                walk = tab_walk(page, TAB_STOPS)
                stops = [s for s in walk if s["tag"] != "body"]
                if len(stops) >= MIN_STOPS:
                    check(f"{name}: {len(stops)}/{TAB_STOPS} Tabs land on a control", True)
                else:
                    check(f"{name}: only {len(stops)}/{TAB_STOPS} Tabs reach any control "
                          f"— keyboard users cannot get into the page", False)

                blind = [s for s in stops if not s["visible"]]
                if blind:
                    b0 = blind[0]
                    check(f"{name}: {len(blind)}/{len(stops)} focus stops draw NO visible "
                          f"ring (e.g. {b0['tag']} '{b0['text']}')", False)
                elif stops:
                    check(f"{name}: all {len(stops)} focus stops draw a visible ring", True)

                # A trap hands focus back to an element already seen instead of
                # moving on; allow one repeat (wrap-around at the end of the page).
                distinct = len({(s["tag"], s["text"]) for s in stops})
                if stops and distinct < len(stops) - 1:
                    check(f"{name}: focus repeats — {distinct} distinct of {len(stops)} "
                          f"stops, looks like a trap", False)

                if errors:
                    check(f"{name}: {len(errors)} page error(s) — {errors[0]}", False)
                page.close()

            ctx.close()
        finally:
            browser.close()

    print(f"\nfatal violations: {total}")
    return list(_RESULTS)
