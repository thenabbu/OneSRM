import sys

import pytest

"""The attendance view toggle must survive a SOFT NAVIGATION, not just a load.

Tapping the Attendance tab is a SWAP, not a reload: the swapped-in toggle must
respond, persist the choice, re-apply it after leaving and returning, and write
once per click (no stacked listener).
"""
import json
import time

from playwright.sync_api import sync_playwright

_RESULTS = []


def _run_attendance_toggle_rearms_after_soft_nav(shared):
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
    base = shared.base

    fails, passes = [], []

    def check(name, cond, detail=""):
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(cond), detail))
        (passes if cond else fails).append(name)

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
        ctx.add_cookies([{"name": "srm_session", "value": tok, "url": base}])
        page = ctx.new_page()

        # Start clean: no saved view, so the server default is what the swap brings.
        page.goto(base + "/attendance", wait_until="networkidle")
        page.evaluate("() => localStorage.removeItem('attView')")

        # ── 1. arrive at the dashboard, then TAP the Attendance tab ──────────
        page.goto(base + "/", wait_until="networkidle")
        page.evaluate("() => { window.__survivesSwap = 'yes'; }")
        page.click("#tab-attendance-tab")
        page.wait_for_selector("#att-view-graph", timeout=15000)

        survived = page.evaluate("() => window.__survivesSwap === 'yes'")
        check("the tab tap was a soft navigation (swap, not a reload)", survived,
              "the document reloaded — the swap path was not exercised, so this run proves nothing")
        if not survived:
            b.close()
            raise AssertionError(f"ATT VIEW REARM: aborted, no swap; {len(passes)} passed")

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
        page.goto(base + "/", wait_until="networkidle")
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

        b.close()


@pytest.fixture(scope="module")
def flow(shared):
    _RESULTS.clear()
    _run_attendance_toggle_rearms_after_soft_nav(shared)
    return list(_RESULTS)


@pytest.mark.parametrize("check_site", [69, 76, 83, 85, 86, 98, 100, 115, 117], ids=lambda n: f"line-{n}")
def test_recorded_check(flow, check_site):
    rows = [r for r in flow if r[0] == check_site]
    assert rows, f"no runtime check recorded for source line {check_site}"
    failed = [r for r in rows if not r[2]]
    assert not failed, f"{len(rows)-len(failed)}/{len(rows)} checks passed at line {check_site}: " + \
        "; ".join(f"{r[1]}: {r[3]}" for r in failed)
