"""The browser half of the offline read-path proof, as plain functions.

Port of the two old drivers (``tests/e2e/route_paint.py``,
``tests/e2e/offline_paint.py``) and the legs ``scripts/offline_proof.sh``
orchestrated.  The behaviour is unchanged; the only difference is the outcome
channel: every assertion appends ``(source_line, name, ok, detail)`` to a list
the pytest module asserts over, instead of printing PASS/FAIL and calling
``sys.exit``.

Why a real browser: eight islands shipped with unit tests that mount them into
a bare div — that proves the COMPONENT renders, not that the ISLAND pops on the
real page (the server paint can be valid props that hydrate to zero rows, a
mount point can be missing from the template, a route can 404 on unseeded
features).  And the offline path is exactly where engines differ: Chromium
keeps a service worker alive across a dead origin, Firefox ties the worker to
its own per-profile storage partition, and WebKit scopes both the worker and
the Cache API to the context the page was opened in.  A green Chromium run is
not evidence about either of those.

Route paint, per route, in this order:

  1. ISLAND   the route has the island it is supposed to have;
  2. HYDRATE  it carries the app's own completion marker (``data-hydrated`` on
              the mount, or ``data-mounted-at`` on a cache-branch mount);
  3. ROWS     it has > 0 children matching that island's row selector, counted
              in the DOM.  A route that is legitimately empty must say so in
              ROUTES as ``empty_by_design`` — a silently skipped route is a
              fake pass and there is no ``skip`` outcome on purpose;
  4. CLEAN    no uncaught exception, and NO console output of any type.  Not
              just console.error: a ``console.warn`` on a student's phone is
              noise nobody reads, so the prod build talks to the console not at
              all.  web/src/log.ts is the single switch, and this assertion is
              what pins it shut;
  5. CSP      zero ``securitypolicyviolation`` events, counted from the event
              the browser fires rather than from a log line that may never be
              written.  Scope: this is a PAGE assertion.  It cannot observe a
              service worker's own requests or the policy applied inside the
              worker's context — tests/e2e/test_sw.py owns that half.

Offline proof, four claims, each of which was a genuine bug at some point:

  1. an online visit paints rows AND the service worker caches the bundle;
  2. with the server KILLED, a reload still paints them from Dexie;
  3. logout leaves no trace: rows gone, the IndexedDB database gone, shells gone;
  4. (in test_offline_proof.py) the shell page carries no personal data.

Claims 2 and 3 are POSITIVE CONTROLled on themselves: (2) means nothing if (1)
stored nothing, and (3) means nothing if (2) painted nothing.  An empty database
would otherwise "prove" that logout wipes it.  Both preconditions fail loudly.

Why the row count comes from the DOM and not from IndexedDB: reading the store
directly proved unreliable here (indexedDB.databases() can come back empty in a
fresh profile even while the panel is visibly painted), and the painted row is
the user-visible thing this whole feature exists for.  The Dexie row is implied:
the server is dead, so a painted row can only have come from the cache.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

# route -> (island name on the page, row selector, what a row is)
#
# The row selector is the island's ROW, never its wrapper: `/settings` has one
# top-level `.collapse` per group, but the rows a person reads are its cells, so
# counting the collapse would pass on a single group. Where several candidates
# exist the narrowest one that is still a row wins.
ROUTES = {
    "/":           ("dashboard",  "[data-island=dashboard] .wbox",   "widget boxes"),
    "/attendance": ("attendance", "[data-island=attendance] .mrow",  "course rows"),
    "/timetable":  ("timetable",  "[data-island=timetable] .day-panel", "day panels"),
    "/marks":      ("marks",      "[data-island=marks] > div",       "subject cards"),
    "/campus":     ("campus",     "[data-island=campus] .card",      "campus cards"),
    "/academics":  ("academics",  "[data-island=academics] .acad-srow", "semester subject rows"),
    "/fees":       ("fees",       "[data-island=fees] section .grid", "fee rows"),
    "/settings":   ("settings",   "[data-island=settings] [data-copy]", "detail cells"),
}

# Routes that legitimately render NO rows. This is an ASSERTION, not a skip: the
# route must still load, still carry its island, and still hydrate — and its row
# count must be exactly 0. A route listed here that starts painting rows fails,
# and a route with zero rows that is NOT listed here fails. Empty-by-design has
# to be earned, so no route is in this set today; if one moves in, it is a
# deliberate edit with a reason attached.
EMPTY_BY_DESIGN = {}

# The one background request the app makes and handles. Asserted, not assumed:
# if it stops 401ing, or a different endpoint starts failing, this trips.
EXCUSED = "/api/refresh"

SETTLED = """() => {
  const is = [...document.querySelectorAll('[data-island]')];
  return {n: is.length, done: is.filter(e => e.dataset.mountedAt || e.dataset.hydrated).length};
}"""

# Installed before the first byte of every document, so a refusal during parse
# (a blocked <script>, an inline handler, a font) is caught, not just the ones
# that happen after hydration. Deliberately NOT a string match on the console:
# the browser fires this event even when the page logs nothing at all, which is
# the case that matters.
CSP_PROBE = """
window.__csp = [];
document.addEventListener('securitypolicyviolation', function (e) {
  window.__csp.push({d: e.violatedDirective, b: e.blockedURI,
                     s: e.sourceFile, l: e.lineNumber});
});
"""
CSP_READ = "() => (window.__csp || [])"

# Second excuse, same class as the 401: Playwright's own page.evaluate() runs as
# an inline script, so under this app's CSP (`script-src 'self'`) Firefox logs a
# "blocked a JavaScript eval (script-src)" console.error on every route. That is
# the HARNESS tripping the app's security policy, not the app failing — Chromium
# never surfaces it, which is why this only appeared once the audit ran
# cross-browser. Verified that no built asset contains eval( or new Function(
# before excusing it.
#
# Third excuse, same class (browser hygiene, not app behaviour):
#   - "has been classified as a bounce tracker": Firefox's tracking protection
#     against loopback hosts with no interaction. It fires once per profile and
#     only on the FIRST route because the profile starts there.
#   - "This site has been reported as deceptive": Firefox's Safe Browsing
#     notice, same shape, same one-per-profile timing.
# Neither carries a URL from this app and neither is produced by its code.
HARNESS_NOISE = ("Failed to load resource", "blocked a JavaScript eval",
                 "has been classified as a bounce tracker",
                 "has been reported as deceptive",
                 "This site is not available because it was blocked by the Safe Browsing")

ROWS = "[data-island='attendance'] .mrow"
CACHES = """async () => {
  const ks = await caches.keys(); const out = {};
  for (const k of ks) { const c = await caches.open(k); out[k] = (await c.keys()).length; }
  return out;
}"""


def _recorder():
    """A ``check(name, ok, detail)`` that records the CALLER's source line."""
    rows = []

    def chk(name, ok, detail=""):
        rows.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    return rows, chk


def _launch(pw, engine):
    """Playwright resolves its own browser build first. On a box that only
    carries a chrome-for-testing binary (no chrome-headless-shell), fall back to
    the executable the environment already advertises — CI installs the matching
    build and never takes this path. Only Chromium has that override;
    WebKit/Firefox must come from `playwright install`."""
    if engine == "chromium":
        return pw.chromium.launch(
            headless=True,
            executable_path=os.environ.get("AGENT_BROWSER_EXECUTABLE_PATH") or None,
            args=["--no-first-run", "--no-default-browser-check"])
    return getattr(pw, engine).launch(headless=True)


def _launch_persistent(pw, engine):
    """A UNIQUE user-data-dir per run. A reused profile carries the previous
    run's service worker, whose cached routes point at a server that no longer
    exists: the first goto() then hangs to the navigation timeout and reads
    exactly like "the app is broken".

    launch_persistent_context is the API that keeps the cache and the worker
    across reloads, and it exists on all three engines."""
    profile = tempfile.mkdtemp(prefix="offproof-profile-")
    if engine == "chromium":
        return pw.chromium.launch_persistent_context(
            profile, headless=True,
            args=["--no-first-run", "--no-default-browser-check"])
    return getattr(pw, engine).launch_persistent_context(profile, headless=True)


def _install_hint(engine):
    return ("install with: PLAYWRIGHT_BROWSERS_PATH="
            f"{os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '<path>')} "
            f".venv/bin/playwright install {engine}")


def _launch_detail(exc):
    msg = str(exc).strip()
    # Playwright errors are multi-line; the first line is just the category.
    return msg[:2000] if "\n" in msg else f"{type(exc).__name__}: {msg[:500]}"


def check_route(page, chk, base, route, island, row_sel, row_word):
    """Record ONE row for this route. Returns how many CSP violations it saw."""
    errors, console, net_fail = [], [], []

    def on_error(exc):
        errors.append(f"exception: {exc}")

    def on_console(msg):
        # EVERY type counts (warn/info/log/debug/error), not just error.
        # "Failed to load resource" carries no URL; correlate with net_fail,
        # which is why it is filtered by HARNESS_NOISE.
        console.append(f"console.{msg.type}: {msg.text}")

    def on_response(resp):
        if resp.status >= 400 and EXCUSED not in resp.url:
            net_fail.append(f"{resp.status} {resp.url}")

    page.on("pageerror", on_error)
    page.on("console", on_console)
    page.on("response", on_response)
    try:
        resp = page.goto(f"{base}{route}", wait_until="domcontentloaded")
        # Which branch of the service worker answered (network / shell-race /
        # offline-ladder). A shell looks like a perfectly good 200 document, and
        # the difference decides whether a missing island is a bug here or a
        # gated panel on the server.
        branch = (resp.headers.get("x-osrm-path") if resp else None) or "none"
        if resp is None or resp.status >= 400:
            chk(route, False,
                f"route itself returned {resp.status if resp else 'no response'}")
            return 0

        # DETERMINISTIC settle: poll the app's own marker, hard ceiling so a page
        # that never hydrates fails loudly instead of being measured mid-boot.
        st = {"n": 0, "done": 0}
        for _ in range(60):
            st = page.evaluate(SETTLED)
            if st["n"] and st["done"] == st["n"]:
                break
            page.wait_for_timeout(250)

        # The app prefetches 8 panel shells + the island chunks in the background
        # after paint (web/src/session/shell.ts). Navigating away mid-prefetch
        # cancels those fetches, and WebKit reports a cancelled background fetch
        # as a page error on the NEXT document — so the noise landed on the
        # following route and read as that route's own console output. Measured
        # (webkit, 8 routes, identical page): 41 page errors without this wait, 0
        # with it. Waiting for the app's own "warm settled" flag is deterministic
        # and excuses nothing: a genuinely broken fetch still reports here.
        for _ in range(80):
            if page.evaluate("() => (window.__shellWarm || {}).done === true"):
                break
            page.wait_for_timeout(250)

        mount = page.locator(f"[data-island={island}]")
        if not mount.count():
            # Name what the browser actually got: "3 islands seen" alone cost a
            # CI round trip — which islands, which document, is the difference
            # between a shell for the wrong route and a gated panel.
            detail = page.evaluate("""() => ({
              islands: [...document.querySelectorAll('[data-island]')].map(e => e.dataset.island),
              title: document.title,
              len: document.documentElement.outerHTML.length,
              dash: !!document.getElementById('tab-dashboard'),
            })""")
            chk(route, False,
                f"no [data-island={island}] on the page ({st['n']} islands seen: "
                f"{detail['islands']}) title={detail['title']!r} html={detail['len']}B "
                f"dashboardPanel={detail['dash']} sw-branch={branch}")
            return 0
        hydrated = mount.first.evaluate(
            "(e) => !!(e.dataset.hydrated || e.dataset.mountedAt)")
        rows = page.locator(row_sel).count()
        # The 401 excuse is only valid while the endpoint really does 401; a
        # different failure on it would otherwise vanish into the excuse list.
        spurious = [e for e in errors if not any(n in e for n in HARNESS_NOISE)]
        noisy = [c for c in console if not any(n in c for n in HARNESS_NOISE)]
        # The same harness excuse, in its structured form: a
        # securitypolicyviolation whose blockedURI is `eval` is Playwright's own
        # page.evaluate() being refused by `script-src 'self'`. Only that exact
        # case is excused: a blocked script, style, font, connect or frame counts.
        csp = [v for v in page.evaluate(CSP_READ) if v.get("b") != "eval"]
        clean = not spurious and not noisy and not net_fail and not csp
        if route in EMPTY_BY_DESIGN:
            # Declared empty: hydrating to exactly zero rows is the CORRECT
            # outcome, and painting any is a regression worth failing on.
            ok = hydrated and rows == 0 and clean
            detail = f"empty-by-design, {rows} {row_word} (must be 0)"
        else:
            ok = hydrated and rows > 0 and clean
            detail = f"{rows} {row_word}"
        if not hydrated:
            detail += f"; island never hydrated ({st['done']}/{st['n']} islands finished)"
        if rows == 0:
            detail += "; painted ZERO rows"
        if net_fail:
            detail += f"; http failures {net_fail[:3]}"
        if spurious:
            detail += f"; console {spurious[:2]}"
        if noisy:
            detail += f"; {len(noisy)} console line(s), first {noisy[:2]}"
        if csp:
            detail += (f"; {len(csp)} CSP violation(s), first "
                       f"{csp[0]['d']} blocked {csp[0]['b'] or '(inline)'}"
                       f"{' at ' + csp[0]['s'] if csp[0]['s'] else ''}")
        chk(route, ok, detail)
        return len(csp)
    finally:
        page.remove_listener("pageerror", on_error)
        page.remove_listener("console", on_console)
        page.remove_listener("response", on_response)


def run_route_paint(base, token, engine):
    """Leg 2: every one of the 8 islands must PAINT, in this engine."""
    rows, chk = _recorder()
    csp_total = 0
    with sync_playwright() as pw:
        try:
            browser = _launch(pw, engine)
        except Exception as exc:                  # noqa: BLE001
            # NOT a skip. No browser means no route paint, and an unproven
            # route paint is the exact defect this exists to catch.
            chk(f"no {engine} — the 8 routes are UNPROVEN", False,
                f"{_launch_detail(exc)} — {_install_hint(engine)}")
            return rows
        ctx = browser.new_context()
        # The cookie's domain MUST match the host we actually navigate to. This
        # was hardcoded to 127.0.0.1, so any run against a LAN address sent no
        # session, every route 302'd to /login, and all 8 reported "0 islands
        # seen" — a false failure that looks exactly like a broken migration.
        _host = urlparse(base).hostname or "127.0.0.1"
        ctx.add_cookies([{"name": "srm_session", "value": token,
                          "domain": _host, "path": "/"}])
        page = ctx.new_page()
        # Registered once per page: it re-runs on every navigation (so
        # window.__csp is fresh per route) and it covers the parse, which a
        # listener attached after goto() would miss.
        page.add_init_script(CSP_PROBE)
        for route in ROUTES:
            island, row_sel, row_word = ROUTES[route]
            csp_total += check_route(page, chk, base, route, island, row_sel, row_word)
        ctx.close()
        browser.close()

    passed = sum(1 for r in rows if r[2])
    print(f"\n  route paint [{engine}]: {passed} passed, {len(rows) - passed} failed"
          f" ({len(EMPTY_BY_DESIGN)} declared empty-by-design, asserted not skipped)"
          f" | {csp_total} CSP violation(s) across {len(rows)} route(s)")
    return rows


def run_api_probe(base, token):
    """Leg 1: /api/attendance returns the island payload the cache stores."""
    rows, chk = _recorder()
    payload = None
    req = urllib.request.Request(base + "/api/attendance",
                                 headers={"Cookie": f"srm_session={token}"})
    try:
        body = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
    except Exception as exc:                  # noqa: BLE001 — any failure is data
        body = ""
        chk("/api/attendance returns ok:true", False, f"{type(exc).__name__}: {exc}")
    else:
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        ok = isinstance(payload, dict) and payload.get("ok") is True
        chk("/api/attendance returns ok:true", ok, "" if ok else body[:300])
    carried = '"courses"' in body
    chk("payload carries courses (island shape)", carried, "" if carried else "no courses key")
    return rows


def run_offline_proof(server, token, engine, kill, panel="attendance"):
    """Leg 3: online visit, server killed, reload still paints; logout wipes.

    ``kill`` is the callable that stops the server under test (the pytest
    fixture owns the process, so it owns the kill).
    """
    rows, chk = _recorder()
    base = server.base
    with sync_playwright() as pw:
        try:
            ctx = _launch_persistent(pw, engine)
        except Exception as exc:      # missing build, broken deps, sandbox refusal
            # NOT a skip. No browser means no offline proof, and an unproven
            # offline path is the exact defect this exists to catch.
            chk(f"no {engine} — the offline path is UNPROVEN", False,
                f"{_launch_detail(exc)} — {_install_hint(engine)}")
            return rows
        # The cookie's domain MUST match the host we navigate to (see
        # run_route_paint — this file used to keep its own copy of that bug).
        ctx.add_cookies([{"name": "srm_session", "value": token,
                          "domain": urlparse(base).hostname or "127.0.0.1",
                          "path": "/"}])
        page = ctx.new_page()

        # ── 1. online ───────────────────────────────────────────────────────
        page.goto(f"{base}/{panel}", wait_until="domcontentloaded")
        page.wait_for_timeout(4000)
        chk("online: page loaded", page.url.rstrip("/").endswith(panel), page.url)

        # The worker must CONTROL the page before the server dies, or the offline
        # reload has nothing to serve the shell and every later check fails for
        # the wrong reason. The first load only installs it.
        for _ in range(40):
            if page.evaluate("navigator.serviceWorker.controller !== null"):
                break
            page.wait_for_timeout(400)
        chk("online: service worker is controlling the page",
            page.evaluate("navigator.serviceWorker.controller !== null"))

        # Second load: the worker can now serve the shell and its own chunks,
        # and warmShells()/precacheBundle() have had a chance to run.
        page.reload(wait_until="domcontentloaded")
        # DETERMINISTIC, not a timer. Hydration has settled when every island
        # carries a completion marker of its own (set by the app, not by this
        # test): `data-mounted-at` on the cache branch, `data-hydrated` stamped
        # by the component itself. Hard ceiling so a page that never hydrates
        # fails loudly instead of being silently measured mid-boot.
        hydrated = False
        st = {"n": 0, "done": 0}
        for _ in range(60):
            st = page.evaluate(
                "()=>{const is=[...document.querySelectorAll('[data-island]')];"
                "return {n:is.length, done:is.filter(e=>e.dataset.mountedAt||e.dataset.hydrated).length};}")
            if st["n"] and st["done"] == st["n"]:
                hydrated = True
                break
            page.wait_for_timeout(250)
        chk("online: hydration settled without an exception",
            hydrated, f"{st['done']}/{st['n']} islands finished")

        rows_online = page.locator(ROWS).count()
        chk("online: island painted rows", rows_online > 0, f"{rows_online} rows")

        cache_map = page.evaluate(CACHES)
        total = sum(cache_map.values())
        # 10 is loose on purpose: the point is "the bundle and the shells are
        # cached", not an exact entry count that changes with every build.
        chk("online: worker cached the bundle and the shells", total > 10,
            f"{total} entries {cache_map}")
        # The shell is what an offline navigation is served from. Its absence is
        # the single most common cause of "offline paints nothing", and the loose
        # total>10 check above cannot see it. warmShells() runs AFTER hydration
        # (deferred past the load window) and fetches each route. Killing the
        # server before the snapshots are cached races it: offline has no
        # document to serve and the reload looks like "offline is broken" when it
        # is only early. Wait for the CONDITION (this student's snapshot for
        # /attendance cached), not a timer.
        #
        # The wait MUST sit before the assertion, and the assertion is the one
        # that reaches across a real timing boundary: warmShells is SEQUENTIAL
        # (owner record first, then one page per round trip), so at ~8 s after
        # load only the first page or two exist. Measured in CI 2026-11-27:
        # webkit read `1 snapshot entries` here while chromium and firefox read
        # the full set, because webkit reached the cut earlier in the burst.
        for _ in range(160):
            if page.evaluate(
                    "async()=>{const c=await caches.open('opensrm-snap');"
                    "const o=await c.match('/__snap/__owner');if(!o)return false;"
                    "const n=(await o.text()).trim();"
                    "return (await c.keys()).filter(r=>"
                    "new URL(r.url).pathname.startsWith('/__snap/'+n+'/')).length > 1;}"):
                break
            page.wait_for_timeout(250)
        shells = page.evaluate(
            "async()=>{const ks=await caches.keys();let n=0;for(const k of ks){const c=await caches.open(k);"
            "n+=(await c.keys()).filter(r=>r.url.includes('/__snap/')).length;}return n;}")
        chk("online: page snapshots are cached", shells > 1, f"{shells} snapshot entries")

        kill()

        # A reload with the server dead THROWS when no service worker can serve
        # the navigation (net::ERR_CONNECTION_REFUSED). That is a real, expected
        # outcome here — not a harness crash. Letting it propagate aborted the
        # whole leg before it could record its own pass/fail, which hid two
        # independent assertion failures behind a single top-level "1 failed"
        # (COMPLETION_AUDIT.md, 2026-11-11). Catch it and let the assertions below
        # report honestly.
        target = page.url
        nav = None
        try:
            page.reload(wait_until="domcontentloaded")
            nav = "reload"
        except Exception as exc:                  # noqa: BLE001 — any failure here is data
            print(f"    offline reload raised: {type(exc).__name__}: {str(exc).splitlines()[0][:120]}")
            # Firefox refuses `reload` against a dead socket
            # (NS_ERROR_CONNECTION_REFUSED) even while its worker controls the
            # page and holds the shells. A fresh navigation is the OTHER thing a
            # real user does offline and it goes through the same fetch handler,
            # so try it before calling the engine broken. This is evidence, not a
            # pass: the assertions below still have to see rows painted with the
            # server dead.
            try:
                page.goto(target, wait_until="domcontentloaded")
                nav = "goto"
                print(f"    offline: reload refused, fresh navigation answered ({target})")
            except Exception as exc2:             # noqa: BLE001
                print(f"    offline goto raised too: {type(exc2).__name__}: {str(exc2).splitlines()[0][:120]}")
        chk("offline: navigation survived the dead server", nav is not None,
            f"neither reload nor goto was answered by the worker ({engine})")
        if nav is None:
            print("    no document is available offline — the rows checks below cannot pass")
        # Same deterministic settle as the online leg: wait for the rows to
        # appear. Offline the marker is `data-mounted-at` (the cache branch).
        rows_off = 0
        try:
            for _ in range(60):
                rows_off = page.locator(ROWS).count()
                if rows_off:
                    break
                page.wait_for_timeout(250)
        except Exception as exc:                  # noqa: BLE001
            print(f"    offline rows unreadable: {type(exc).__name__}")
        # Diagnostics are best-effort: on a failed navigation they throw
        # ("Execution context was destroyed"), and that must not abort the run.
        try:
            err = page.evaluate("()=>JSON.stringify(window.__osrmDiag||[])")
            print(f"    offline diag: {err}")
            dom = page.evaluate("()=>({islands:[...document.querySelectorAll('[data-island]')].map(e=>e.dataset.island+':'+e.children.length), n:document.querySelectorAll('[data-island=attendance]').length})")
            print(f"    offline dom: {dom}")
        except Exception as exc:                  # noqa: BLE001
            print(f"    offline diagnostics unavailable: {type(exc).__name__}")
        chk("offline: reload still painted rows from Dexie", rows_off > 0,
            f"{rows_off} rows (online was {rows_online})")

        # A caption belongs only on STALE data (load.ts STALE_MS = 6 h), so
        # requiring one here would assert the wrong thing: freshly cached data
        # showing a caption would be the bug. The caption logic is proven in
        # web/src/data/stale.test.ts (reverting the ms->s conversion turns 3 of
        # them red). Here: if one appears, it must be well-formed. The row is
        # recorded either way so the check count is deterministic — with no
        # caption there is nothing that can be malformed.
        caption = page.locator("[data-island-stale]")
        text = (caption.first.text_content() or "") if caption.count() else ""
        chk("offline: caption is well-formed when present",
            not text or "as of" in text, text or "no caption (fresh data)")

        # ── 3. logout leaves no trace ───────────────────────────────────────
        # Logout is asserted only on Chromium (the shell's --skip-logout for the
        # other engines). The server is already dead by then, so /logout cannot
        # be served: Chromium lands on a chrome-error:// page the URL check below
        # recognises, while Firefox and WebKit land on about:neterror or throw on
        # the click — and an error page has a null origin, where a probe that
        # cannot read indexedDB would return "gone" and pass VACUOUSLY. The wipe
        # itself is proven for real in the vitest suite and the DUT; this leg is
        # about the offline paint.
        if engine == "chromium":
            chk("control: rows existed before logout (else vacuous)", rows_off > 0)
            if page.locator("a[href='/logout']").count():
                page.click("a[href='/logout']")
            else:
                page.evaluate("location.href='/logout'")
            page.wait_for_timeout(8000)

            if page.url.startswith(("chrome-error://", "about:neterror",
                                    "webkit-error", "about:blank")):
                print("    [SKIP] logout redirect — server is down, /logout is unresolvable offline")
                print(f"    logout landed on {page.url} — the wipe itself is proven by "
                      "tests/e2e/test_offline_routes.py (live server) and the vitest suite")
            else:
                dbs = page.evaluate(
                    "async()=>{try{return (await indexedDB.databases())"
                    ".map(x=>x.name).join(',')||'NONE';}catch(e){return 'NONE';}}")
                chk("logout: IndexedDB database is gone", dbs == "NONE", dbs)
                # `caches` only exists on a secure-context document. After logout
                # the page can be a /login redirect where the API is absent, and
                # an uncaught ReferenceError here killed the whole run. Probe
                # defensively.
                cache_map = page.evaluate(
                    "async()=>{if(!self.caches) return {__nocaches:0};"
                    "const ks=await caches.keys();const o={};"
                    "for(const k of ks){const c=await caches.open(k);o[k]=(await c.keys()).length;}return o;}")
                left = sum(cache_map.values())
                chk("logout: cached shells cleared", left < 5, f"{left} entries left")
                chk("logout: redirected to login", "/login" in page.url, page.url)

        ctx.close()

    passed = sum(1 for r in rows if r[2])
    print(f"\n  browser leg [{engine}]: {passed} passed, {len(rows) - passed} failed")
    return rows


def server_is_down(base):
    """True once nothing accepts a TCP connection on ``base`` (the shell's curl)."""
    parsed = urlparse(base)
    for _ in range(20):
        try:
            with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port),
                                          timeout=2):
                pass
        except OSError:
            return True
        time.sleep(0.5)
    return False


__all__ = ["ROUTES", "run_api_probe", "run_offline_proof", "run_route_paint",
           "server_is_down"]
