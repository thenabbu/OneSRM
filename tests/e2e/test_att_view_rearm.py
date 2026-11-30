"""The attendance view toggle must survive a SOFT NAVIGATION, not just a load.

`web/src/data/attView.ts` used to bind once at boot. The buttons live INSIDE the
route (`#att-view-graph` / `#att-view-table` in attendance.html), and
`nav/softNav.ts` replaces everything between the `route:start` / `route:end`
comment markers — so after a tab tap those buttons are new nodes with no
listener, while the restore that would have re-armed them had already run (and
returned early, because the attendance markup was not on the page yet).

Reported symptoms, all one cause: the switch randomly stops working, the choice
does not persist, and the page feels stuck. It only reproduces when the user
ARRIVES by tapping a tab, which is the one path a `page.goto()`-based DUT never
walks — so the DUT stayed green while the product was broken.

Asserts, on a seeded server in Chromium:
  * tapping the Attendance tab is a SWAP, not a reload (a window marker survives);
  * after the swap the toggle responds: graph -> table flips both nodes;
  * the click PERSISTS the choice (localStorage.attView);
  * tapping away and back re-applies the saved view to the new nodes;
  * one click writes ONCE — a re-arm that stacked a second listener would write
    twice (the guard is per element, and this is the case it exists for).

Run: DATA_DIR=/tmp/x DUT_BASE=http://127.0.0.1:P \
       python tests/e2e/test_att_view_rearm.py
Needs a LIVE seeded gunicorn on DUT_BASE sharing DATA_DIR (scripts/dut_server.sh).
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
BASE = os.environ.get("DUT_BASE", "http://127.0.0.1:18187")
from tests._seed import require_own_server

require_own_server(BASE)

FAILS = []
PASSES = []


def check(name, cond, detail=""):
    (PASSES if cond else FAILS).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))


def main():
    from playwright.sync_api import sync_playwright

    from tests._seed import mint_token, seed

    seed()
    attendance = {"courses": [
        {"code": "21CSC201J", "description": "DATA STRUCTURES AND ALGORITHMS", "max_hours": "46", "attended": "45", "absent": "1"},
        {"code": "21CSC202J", "description": "OPERATING SYSTEMS", "max_hours": "44", "attended": "30", "absent": "14"},
        {"code": "21CSC203P", "description": "ADVANCED PROGRAMMING PRACTICE", "max_hours": "55", "attended": "30", "absent": "25"},
    ]}
    from app import app as A
    c = A.db()
    c.execute("UPDATE users SET attendance_json=?, last_fetch=? WHERE netid='zz9999'",
              (json.dumps(attendance), int(time.time())))
    c.commit()
    c.close()
    tok = mint_token()

    state = """() => ({
      graphHidden: document.getElementById('att-graph')?.hidden,
      tableHidden: document.getElementById('att-table')?.hidden,
      saved: localStorage.getItem('attView'),
      graphPressed: document.getElementById('att-view-graph')?.getAttribute('aria-pressed'),
      tablePressed: document.getElementById('att-view-table')?.getAttribute('aria-pressed'),
      tableActive: document.getElementById('att-view-table')?.classList.contains('btn-active'),
    })"""

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
        ctx.add_cookies([{"name": "srm_session", "value": tok, "url": BASE}])
        page = ctx.new_page()

        # Start clean: no saved view, so the server default is what the swap brings.
        page.goto(BASE + "/attendance", wait_until="networkidle")
        page.evaluate("() => localStorage.removeItem('attView')")

        # ── 1. arrive at the dashboard, then TAP the Attendance tab ──────────
        page.goto(BASE + "/", wait_until="networkidle")
        page.evaluate("() => { window.__survivesSwap = 'yes'; }")
        page.click("#tab-attendance-tab")
        page.wait_for_selector("#att-view-graph", timeout=15000)

        survived = page.evaluate("() => window.__survivesSwap === 'yes'")
        check("the tab tap was a soft navigation (swap, not a reload)", survived,
              "the document reloaded — the swap path was not exercised, so this run proves nothing")
        if not survived:
            b.close()
            print(f"ATT VIEW REARM: {len(PASSES)} passed, {len(FAILS)} failed (ABORTED: no swap)")
            return 1

        s = page.evaluate(state)
        check("swapped-in markup starts on the server default (graph)",
              s["graphHidden"] is False and s["tableHidden"] is True, str(s))

        # ── 2. the click must actually do something ───────────────────────────
        page.click("#att-view-table")
        page.wait_for_timeout(200)
        s = page.evaluate(state)
        check("TAP AFTER A SWAP FLIPS THE VIEW (the reported dead button)",
              s["graphHidden"] is True and s["tableHidden"] is False, str(s))
        check("...and persists the choice", s["saved"] == "table", str(s["saved"]))
        check("...and moves the pressed/active state with it",
              s["tablePressed"] == "true" and s["graphPressed"] == "false" and s["tableActive"] is True,
              str(s))

        # ── 3. leave and come back: the saved view must be re-applied ─────────
        page.goto(BASE + "/", wait_until="networkidle")   # reset to a known route
        page.evaluate("() => { window.__survivesSwap = 'yes'; }")
        page.click("a[href='/marks']")
        page.wait_for_timeout(400)
        page.click("#tab-attendance-tab")
        page.wait_for_selector("#att-view-graph", timeout=15000)
        s = page.evaluate(state)
        check("coming back re-applies the SAVED view to the new nodes",
              s["tableHidden"] is False and s["graphHidden"] is True, str(s))
        check("...without losing it", s["saved"] == "table", str(s["saved"]))

        # ── 4. one click, one write (the stacked-listener guard) ──────────────
        page.evaluate("""() => {
          window.__writes = [];
          const real = Storage.prototype.setItem;
          Storage.prototype.setItem = function (k, v) {
            if (k === 'attView') window.__writes.push(v);
            return real.call(this, k, v);
          };
        }""")
        page.click("#att-view-graph")
        page.wait_for_timeout(200)
        writes = page.evaluate("() => window.__writes")
        s = page.evaluate(state)
        check("the click still flips back to graph",
              s["graphHidden"] is False and s["tableHidden"] is True and s["saved"] == "graph", str(s))
        check("ONE CLICK WRITES ONCE (no stacked listener from the re-arm)",
              writes == ["graph"], str(writes))

        page.screenshot(path="/tmp/att-view-rearm.png", full_page=False)
        b.close()

    print(f"\nATT VIEW REARM: {len(PASSES)} passed, {len(FAILS)} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
