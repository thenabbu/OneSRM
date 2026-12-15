#!/usr/bin/env python3
"""Seeded browser journeys: the shell, four panels by REAL navigation, SCOPE
partial data, the two newer surfaces (Faculty, Helper) on fixture sources, one
control that must not navigate, and one sync failure that must not destroy the
page.

Every check asserts RENDERED state — a visible row, a visible label, an intended
empty/404 state — never "the request returned 200". The seed is the repo's own:
`tests/_seed.seed_rich` + `tests/_scope_fixture` (fabricated zz9999, no real
student), `tests/faculty_fixtures` for the directory, and a `helper_cache` row
built from a fixture payload for Helper.

Egress: the browser aborts and counts every non-loopback request (and this suite
fails if anything tried to leave the origin). The SERVER makes no upstream call
because both freshness gates are satisfied — the blob is either complete+fresh
or partial with the missing ops stamped `err_ts` (what a sync leaves behind when
an op fails permanently), so `scope_needs_sync()` is False and no kick is armed,
and `last_fetch` is fresh so the portal auto-sync is a no-op. The Helper render
path is the one that can spawn threads: `service.kick()` only spawns when the
catalog is stale/missing, so the seed writes a FRESH catalog too, and the single
seeded subject already has a fresh payload.

Run: DATA_DIR=<fresh dir> DUT_BASE=http://127.0.0.1:<port> \
     python tests/e2e/test_seeded_journeys.py
"""
import json
import os
import re
import sqlite3
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
BASE = os.environ.get("DUT_BASE", os.environ.get("BASE_URL",
                                                 "http://127.0.0.1:18181")).rstrip("/")
os.environ.setdefault("DATA_DIR", "/tmp/osrm-seeded-journeys")
DATA = os.environ["DATA_DIR"]

from _seed import PERSONAL, mint_token, require_own_server, seed_rich  # noqa: E402

require_own_server(BASE)

import _scope_fixture  # noqa: E402
import faculty_fixtures  # noqa: E402

CODE = "21CSC201J"
SUBJECT = "Data Structures And Algorithm"
HELPER_TITLE = "DSA End Semester 2025 (fixture)"
PAPER_TITLE = "DSA CAT-1 2024 (fixture)"
PAPER_CHIP = "Nov 2024"
FEE_ROW = "Registration Fee"

# ── seed ────────────────────────────────────────────────────────────────────
seed_rich()
assert _scope_fixture.inject(DATA) > 0, "scope fixture injected nothing"


def db():
    c = sqlite3.connect(os.path.join(DATA, "srm.db"))
    c.row_factory = sqlite3.Row
    return c


def seed_faculty():
    """The directory the Faculty tab reads — repo fixtures, no network."""
    from app import app as A
    with A.app.app_context():
        import app.db as DB
        from app.faculty import refresh, store
        refresh.seed(faculty_fixtures.srmup_dumps())
        with DB.transaction():
            store.meta_set(DB.db(), "list_refreshed_at", int(time.time()))


def seed_helper():
    """One timetable subject + its cached THE HELPER payload + a fresh catalog.

    Written through the rows the view model reads, so the page renders fixture
    data with no adapter call at all: `kick()` finds nothing stale to spawn.
    """
    from app import app as A
    from app.helper import service

    gk = A._group_key(dict(PERSONAL, **{}))
    now = int(time.time())
    c = db()
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()
    assert gid, "seed_rich did not create the timetable group"
    c.execute("""INSERT INTO timetable_subjects(group_id, code, name, credits, is_custom)
                 VALUES(?,?,?,3,0)
                 ON CONFLICT(group_id, code) DO UPDATE SET name=excluded.name""",
              (gid[0], CODE, SUBJECT))
    catalog = {"fetched_at": now, "subjects": [
        {"code": CODE, "name": SUBJECT, "semester": 3,
         "href": f"/semesters/3/subjects/{SUBJECT.replace(' ', '%20')}"}]}
    payload = {"source": "thehelpers", "status": "ok", "fetched_at": now,
               "groups": [{"key": "pyqs", "label": "Previous year papers",
                           "items": [{"title": HELPER_TITLE,
                                      "url": "/file/dsa-endsem-2025.pdf",
                                      "meta": "PDF", "kind": "pdf", "direct": ""}]}]}
    # Both sources, because the page lists one stat per source and a
    # half-seeded subject renders "still fetching from one source".
    # meta is the session month: the papers card prints it as the chip.
    papers = {"source": "dspace", "status": "ok", "fetched_at": now,
              "groups": [{"key": "papers", "label": "Question papers",
                          "items": [{"title": PAPER_TITLE, "meta": PAPER_CHIP,
                                     "url": "/bitstream/dsa-cat1-2024.pdf",
                                     "kind": "pdf", "direct": ""}]}]}
    for key, data in ((service.CATALOG_KEY, catalog),
                      (service._key("thehelpers", {"code": CODE}), payload),
                      (service._key("dspace", {"code": CODE}), papers)):
        c.execute("""INSERT INTO helper_cache(key, data, fetched_at) VALUES(?,?,?)
                     ON CONFLICT(key) DO UPDATE SET data=excluded.data,
                     fetched_at=excluded.fetched_at""",
                  (key, json.dumps(data), now))
    c.commit()
    c.close()


def write_partial_scope():
    """A sync that landed the fee ledger and permanently failed the academics ops.

    The drop set is DERIVED from `app.scope.ops.FEATURES["academics"]` — the
    registry the view model gates on — never a hand-list: a new academics op
    would otherwise leave the panel eligible and this leg would pass on a page
    it never emptied.

    `err_ts` is the app's OWN backoff stamp: it keeps `scope_needs_sync()` False,
    which is what stops a background kick from reaching the portal here.
    """
    from app.scope.ops import FEATURES
    now = int(time.time())
    blob = _scope_fixture.build(now)
    dropped = [op for op in FEATURES["academics"] if op in blob]
    assert dropped, "the academics op set is empty — the partial leg proves nothing"
    for op in dropped:
        blob[op] = {"data": [], "ts": 0, "err_ts": now}
    c = db()
    c.execute("UPDATE users SET scope_json=?, scope_fetched_at=? WHERE netid='zz9999'",
              (json.dumps(blob), now))
    c.commit()
    c.close()
    return blob, dropped


seed_faculty()
seed_helper()
TOK = mint_token()

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


# ── browser helpers ─────────────────────────────────────────────────────────
# A nav click soft-navigates (history.pushState + an in-place region swap), so a
# duplicate navigation is a SECOND pushState or a real document load. Both are
# counted: __navCount for the history calls, `loads` for framenavigated.
HOOK = """() => {
  window.__navCount = 0;
  const ps = history.pushState, rs = history.replaceState;
  history.pushState = function (...a) { window.__navCount++; return ps.apply(this, a); };
  history.replaceState = function (...a) { window.__navCount++; return rs.apply(this, a); };
  return true;
}"""

PANELS = {
    # route -> (island id, selector for a rendered row, seeded text in it)
    # The attendance panel's DEFAULT view is the graph, which prints no course
    # code; the table is the view that carries it, and the journey opens it like
    # a student would (see the attendance leg below).
    # The attendance table is a sibling of the island (the island wraps the
    # month rows), so the row selector is scoped to the panel, not the island.
    "attendance": ("attendance", "#tab-attendance .att-table tbody tr:visible", CODE),
    "marks": ("marks", "[data-island=marks] > div:visible", "21CSS201T"),
    "timetable": ("timetable", "[data-island=timetable] .day-panel:visible", "Test Hall"),
    "fees": ("fees", "[data-island=fees] section .grid:visible", FEE_ROW),
}


def rows(page, sel, tries=40):
    for _ in range(tries):
        n = page.locator(sel).count()
        if n:
            return n
        page.wait_for_timeout(250)
    return 0


def main():
    from playwright.sync_api import sync_playwright

    offsite = []

    def guard(route):
        if re.match(r"^https?://(127\.0\.0\.1|localhost)([:/]|$)", route.request.url):
            route.continue_()
        else:
            offsite.append(route.request.url)
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        ctx.route("**/*", guard)
        ctx.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])
        page = ctx.new_page()
        page_errors = []
        page.on("pageerror", lambda e: page_errors.append(str(e).splitlines()[0][:120]))
        loads = {"n": 0}

        def on_nav(frame):
            if frame == page.main_frame:
                loads["n"] += 1
        page.on("framenavigated", on_nav)

        # ── 1. the shell, then the four data panels by real navigation ──────
        print("\n── 1. authenticated shell + four panels by navigation")
        page.goto(BASE + "/", wait_until="networkidle")
        # The attendance panel's default view is the graph, which draws no
        # course code; the table prints it and is the marker the seed carries.
        page.evaluate("() => localStorage.setItem('attView', 'table')")
        page.reload(wait_until="networkidle")
        page.evaluate(HOOK)
        state0 = page.evaluate("""() => fetch('/api/scope/status')
            .then(r => r.json()).then(d => d.state)""")
        check("the shell renders for the signed-in student",
              page.evaluate("() => document.body.dataset.netid") == "zz9999",
              page.evaluate("() => document.body.outerHTML.slice(0, 80)"))
        check("the navbar is present on the shell",
              page.locator(".navbar.hidden nav a[data-tab]").count() >= 5)

        for tab, (island, sel, want) in PANELS.items():
            before = page.evaluate("() => window.__navCount")
            # A soft swap keeps the SAME document; a full load (the duplicate
            # navigation this guards against) would drop this marker.
            page.evaluate("() => { window.__alive = true; }")
            page.click(f'.navbar.hidden nav a[data-tab="{tab}"]')
            # The swap is async (fetch → parse → replace the region), so wait for
            # the new panel instead of reading the old one. ATTACHED, not
            # visible: the attendance island is the month-rows block, which the
            # table view hides, and the timetable panel opens on TODAY with its
            # day tabs radio-toggled. Waiting for visibility there is a race
            # that only resolves on the slower of the two (measured: 43 polls
            # resolved to hidden on CI while the same code passed locally).
            page.wait_for_url(f"**/{tab}")
            page.wait_for_selector(f"[data-island={island}]", state="attached", timeout=20000)
            scope = "main"
            if tab == "attendance":
                page.wait_for_selector("#att-table", state="attached", timeout=20000)
                if page.evaluate("""() => { const t = document.getElementById('att-table');
                                             return !t || t.hasAttribute('hidden'); }"""):
                    page.click("#att-view-table")   # the view that prints the code
                page.wait_for_timeout(400)
            elif tab == "timetable":
                # The seed's slot sits on Monday and the panel opens on TODAY,
                # so tap that day like a student would; asserting the default
                # paint would pass before hydration and fail after it.
                page.wait_for_selector("label[for=day-Monday]", timeout=20000)
                page.click("label[for=day-Monday]")
                scope = "#panel-Monday"
                page.wait_for_timeout(300)
            n = rows(page, sel)
            text = page.inner_text(scope)
            dbg = page.evaluate("""() => {
                const t = document.getElementById('att-table');
                const trs = [...document.querySelectorAll('.att-table tbody tr')];
                return {hidden: t ? t.hasAttribute('hidden') : 'no-node',
                        trs: trs.length, vis: trs.filter(r => r.offsetParent !== null).length,
                        pressed: (document.getElementById('att-view-table') || {}).getAttribute
                                 ? document.getElementById('att-view-table').getAttribute('aria-pressed') : null};
            }""") if tab == "attendance" else {}
            state = page.evaluate("""() => ({path: location.pathname,
                                            nav: window.__navCount,
                                            alive: window.__alive === true,
                                            panels: document.querySelectorAll('[data-island]').length})""")
            check(f"nav {tab}: the click swapped the route in place (one pushState, same document)",
                  state["path"] == "/" + tab and state["nav"] == before + 1
                  and state["alive"], json.dumps(state))
            check(f"nav {tab}: the panel shows its seeded data, not a blank shell",
                  n > 0 and want in text,
                  f"{n} rows, wanted {want!r} {dbg} || {text[:160]!r}")
            check(f"nav {tab}: one panel on the page, no sibling swap",
                  page.locator(f"[data-island={island}]").count() == 1,
                  f"panels={state['panels']}")

        # ── 2. a control click must not navigate ────────────────────────────
        print("\n── 2. a control click does not change route or navigate")
        page.goto(BASE + "/attendance", wait_until="networkidle")
        page.evaluate(HOOK)
        page.wait_for_selector("#att-view-graph", timeout=15000)
        before = page.evaluate("() => window.__navCount")
        nloads = loads["n"]
        page.click("#att-view-graph")
        page.wait_for_timeout(600)
        ctl = page.evaluate("""() => ({path: location.pathname, href: location.href,
                                       nav: window.__navCount,
                                       tableHidden: document.getElementById('att-table').hasAttribute('hidden'),
                                       pressed: document.getElementById('att-view-graph').getAttribute('aria-pressed'),
                                       rows: document.querySelectorAll('[data-island=attendance] .mrow').length})""")
        check("the view toggle did not change the route or push a second history entry",
              ctl["path"] == "/attendance" and ctl["nav"] == before and loads["n"] == nloads,
              json.dumps(ctl))
        check("the toggle changed the view IN PLACE (graph on, table hidden, rows kept)",
              ctl["tableHidden"] and ctl["pressed"] == "true" and ctl["rows"] > 0,
              json.dumps(ctl))

        # ── 3. SCOPE partial data: what the sync did land still renders ─────
        print("\n── 3. SCOPE partial data renders, and the missing panel is honest")
        _, dropped = write_partial_scope()
        print(f"     academics ops stamped as failed: {dropped}")
        page.goto(BASE + "/fees", wait_until="networkidle")
        n = rows(page, "[data-island=fees] section .grid:visible")
        fees_text = page.inner_text("main")
        check("partial scope: /fees still renders the ledger it DOES hold",
              n > 0 and FEE_ROW in fees_text, f"{n} rows")
        r = page.goto(BASE + "/academics", wait_until="networkidle")
        check("partial scope: /academics is an honest 404, not a blank 200",
              r is not None and r.status == 404, f"status={r.status if r else None}")
        page.goto(BASE + "/", wait_until="networkidle")
        nav = page.evaluate("""() => ({
            fees: document.querySelectorAll('.navbar.hidden nav a[href="/fees"]').length,
            academics: document.querySelectorAll('.navbar.hidden nav a[href="/academics"]').length})""")
        check("partial scope: the nav carries Fees and withholds Academics",
              nav["fees"] >= 1 and nav["academics"] == 0, json.dumps(nav))
        _scope_fixture.inject(DATA)          # restore: siblings share this DATA_DIR

        # ── 4. Faculty: a newer surface, fixture directory, real navigation ──
        print("\n── 4. Faculty renders its fixture directory")
        page.goto(BASE + "/", wait_until="networkidle")
        page.click('.navbar.hidden nav a[data-tab="faculty"]')
        page.wait_for_url("**/faculty")
        page.wait_for_selector("#tab-faculty", timeout=15000)
        fac = page.inner_text("main")
        total = page.evaluate("""() => {
            const m = document.body.innerText.match(/(\\d+) listed on srmup/);
            return m ? Number(m[1]) : 0; }""")
        check("faculty: the tab renders the seeded directory (a counted roster)",
              total > 0, f"{total} listed; has search box={page.locator('input[name=q]').count()}")
        check("faculty: the page is the Faculty tab, not the dashboard",
              page.url.endswith("/faculty")
              and page.locator("#tab-faculty").count() == 1
              and page.locator("[data-island=dashboard]").count() == 0, page.url)

        # ── 5. Helper: the subject card and one fixture source's file ───────
        print("\n── 5. Helper renders the fixture source")
        page.goto(BASE + "/helper", wait_until="networkidle")
        page.wait_for_selector("#tab-helper", timeout=15000)
        page.wait_for_timeout(600)
        helper_text = page.inner_text("main")
        check("helper: the seeded subject is listed with BOTH sources' counts",
              SUBJECT in helper_text and re.search(r"1 paper", helper_text) is not None
              and re.search(r"1 file", helper_text) is not None,
              helper_text[:180].replace("\n", " | "))
        page.click(f'a[href*="subject={CODE}"]')
        page.wait_for_url("**/helper?**")
        page.wait_for_timeout(800)
        detail = page.inner_text("main")
        # The papers card prints each paper as a session chip and carries the
        # title in the link's accessible name (app/templates/helper.html); the
        # PYQ card prints the file title. Assert what each one really renders.
        papers_ok = page.evaluate("""(t) => [...document.querySelectorAll('a[title]')]
            .some(a => (a.getAttribute('title') || '').includes(t))""", PAPER_TITLE)
        check("helper: the subject page renders both fixture cards and their files",
              HELPER_TITLE in detail and papers_ok and PAPER_CHIP in detail
              and re.search(r"previous year papers", detail, re.I) is not None
              and re.search(r"question papers", detail, re.I) is not None,
              f"title-in-link={papers_ok} chip={PAPER_CHIP in detail} "
              f"{detail[:160]}".replace("\n", " | "))

        # ── 6. a failed sync keeps the paint, and the next click recovers ───
        print("\n── 6. sync failure does not destroy the page; the next click recovers")
        page.goto(BASE + "/attendance", wait_until="networkidle")
        page.evaluate(HOOK)
        before = page.evaluate("() => window.__navCount")
        nloads = loads["n"]
        page.route("**/api/refresh", lambda r: r.fulfill(
            status=502, content_type="application/json",
            body=json.dumps({"ok": False, "error": "sync failed (fixture)"})))
        page.click("[data-refresh]")
        toast = page.wait_for_selector("#error-toast:not(.hidden)", timeout=8000)
        failed = page.evaluate("""() => ({
            path: location.pathname, nav: window.__navCount,
            rows: document.querySelectorAll('[data-island=attendance] .mrow').length,
            toast: (document.getElementById('error-toast') || {}).textContent || ''})""")
        check("failure: the server's own message is shown, the rows are untouched, "
              "the route did not move",
              failed["path"] == "/attendance" and failed["nav"] == before
              and loads["n"] == nloads and failed["rows"] > 0 and bool(failed["toast"]),
              json.dumps(failed))
        page.unroute("**/api/refresh")
        page.click("[data-refresh]")
        page.wait_for_timeout(2000)
        ok2 = page.evaluate("""() => ({
            path: location.pathname, nav: window.__navCount,
            busy: document.querySelector('[data-refresh]').getAttribute('aria-disabled'),
            rows: document.querySelectorAll('[data-island=attendance] .mrow').length})""")
        check("recovery: the next click clears the busy state and keeps the data",
              ok2["busy"] is None and ok2["rows"] > 0 and ok2["path"] == "/attendance",
              json.dumps(ok2))

        # ── 7. nothing left the origin, nothing threw ──────────────────────
        print("\n── 7. egress and page health")
        check("no request tried to leave the origin", not offsite, str(offsite[:3]))
        check("zero uncaught page exceptions", not page_errors, "; ".join(page_errors[:2]))
        check("this run armed no new sync (the state word did not move, nothing in flight)",
              page.evaluate("""() => fetch('/api/scope/status')
                  .then(r => r.json()).then(d => d.state)""") == state0 != "running",
              f"before={state0} after=this check's fetch")

        browser.close()

    fails = [n for n, ok in results if not ok]
    print(f"\nTOTAL: {len(results)} checks | PASS {len(results) - len(fails)} | FAIL {len(fails)}")
    if fails:
        print("FAILED: " + ", ".join(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
