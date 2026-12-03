import pytest

"""DUT for the official-timetable UI: seed official rows, boot, drive the
browser, DOM-assert the contract, screenshot desktop+mobile for vision QA."""
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))


_RESULTS = []

EXPECTED_CHECKS = [
    "synced badge removed (obsolete)",
    "edit history archived (absent)",
    "corrected 09:30 rendered",
    "no raw 08:30 anywhere",
    "legacy 16:00 gone",
    "lunch divider present",
    "Soon badge retired",
    "tag: neutral base (comfortable ≥75)",
    "tag: zero margin",
    "tag: must attend (below 75)",
    "edit button archived (absent)",
    "save API 403 while archived",
    "mobile: synced badge absent",
    "no horizontal overflow @393",
]


def _run_dut_official_tt(own_server):
    import tests._seed as seed_mod

    seed_mod.seed(with_payload=False)

    # official grid for the seeded group (real fixture, sanitized)
    import app.app as A

    tt = A.parse_timetable((REPO / "tests/fixtures/timetable_form10.html").read_text())
    A._save_timetable_group("zz9999", {"personal": seed_mod.PERSONAL, "courses": [], "timetable": tt})
    # three attendance tiers round-robined over the fixture codes → the rim shows
    # grey (comfortable) / faded yellow (zero margin) / faded red (below 75) at once
    _TIER = [(40, 40), (3, 4), (1, 4)]
    _codes = sorted({c for d in tt["grid"].values() for c in d.values() if c})
    _att = [{"code": c, "description": tt["legend"].get(c, ""),
             "attended": _TIER[i % 3][0], "max_hours": _TIER[i % 3][1]}
            for i, c in enumerate(_codes)]
    _cc = A.db()
    _cc.execute("UPDATE users SET attendance_json=? WHERE netid='zz9999'",
                (json.dumps({"courses": _att}),))
    _cc.commit(); _cc.close()
    token = seed_mod.mint_token()

    from playwright.sync_api import sync_playwright

    port = own_server.port

    # screenshots land beside the suite (worktree-local, exists everywhere);
    # CI uploads them as artifacts, dev keeps them under the worktree
    cd = os.environ.get("DUT_SHOT_DIR") or os.path.join(REPO, "tests", ".shots-tt-dut")
    OUT = Path(cd); OUT.mkdir(parents=True, exist_ok=True)
    fails = []


    def check(name, ok, detail=""):
        _RESULTS.append((name, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
        if not ok:
            fails.append(name)


    with sync_playwright() as p:
        b = p.chromium.launch(args=["--font-render-hinting=none", "--force-color-profile=srgb"])
        ctx = b.new_context(viewport={"width": 1440, "height": 900},
                            device_scale_factor=2)
        ctx.add_cookies([{"name": "srm_session", "value": token, "url": f"http://127.0.0.1:{port}"}])
        pg = ctx.new_page()
        pg.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
        pg.click("#tab-timetable-tab")
        pg.wait_for_selector("#tab-timetable", state="visible")
        pg.wait_for_timeout(400)

        body = pg.inner_text("#tab-timetable")
        check("synced badge removed (obsolete)", "Synced from portal" not in body)
        check("edit history archived (absent)", "Edit history" not in body)
        check("corrected 09:30 rendered", "09:30" in body)
        check("no raw 08:30 anywhere", "08:30" not in body)
        check("legacy 16:00 gone", "16:00" not in body)
        check("lunch divider present", "Lunch" in body)
        check("Soon badge retired", "Soon" not in body and pg.locator(".tt-badge--soon").count() == 0)
        # the attendance signal moved from a left rim strip to an inline tag in
        # the row tail with the reference redesign; the three tiers must still
        # render simultaneously (neutral / zero-margin / must-attend).
        check("tag: neutral base (comfortable ≥75)", pg.locator(".tt-tag--ok").count() > 0)
        check("tag: zero margin", pg.locator(".tt-tag--warn").count() > 0)
        check("tag: must attend (below 75)", pg.locator(".tt-tag--danger").count() > 0)

        # archive contract (default TIMETABLE_EDITOR=archived): no edit entry
        check("edit button archived (absent)", pg.locator("#tt-edit-btn").count() == 0)
        resp = ctx.request.post(f"http://127.0.0.1:{port}/api/timetable",
                                data='{"slots": {}, "custom_subjects": []}',
                                headers={"Content-Type": "application/json"})
        check("save API 403 while archived", resp.status == 403, str(resp.status))
        pg.screenshot(path=str(OUT / "1-desktop-timetable.png"))
        ctx.close()

        # mobile 393px (DUT convention)
        ctx2 = b.new_context(viewport={"width": 393, "height": 852}, device_scale_factor=2,
                             is_mobile=True, has_touch=True)
        ctx2.add_cookies([{"name": "srm_session", "value": token, "url": f"http://127.0.0.1:{port}"}])
        pg2 = ctx2.new_page()
        pg2.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
        pg2.click("a[aria-label='Timetable tab']")
        pg2.wait_for_selector("#tab-timetable", state="visible")
        pg2.wait_for_timeout(500)
        mbody = pg2.inner_text("#tab-timetable")
        check("mobile: synced badge absent", "Synced from portal" not in mbody)
        sw = pg2.evaluate("document.documentElement.scrollWidth")
        check("no horizontal overflow @393", sw <= 393, f"scrollWidth={sw}")
        pg2.screenshot(path=str(OUT / "3-mobile-timetable.png"), full_page=False)
        ctx2.close()
        b.close()
    print()
    print("FAILS:", fails or "none")


@pytest.fixture(scope="module")
def flow(own_server):
    _RESULTS.clear()
    _run_dut_official_tt(own_server)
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
