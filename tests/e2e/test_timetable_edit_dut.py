import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))

_RESULTS = []

EXPECTED_CHECKS = [
    "bundle published the editor bridge",
    "bundle ACTUALLY bound the editor (timetable.js did NOT)",
    "edit entry point rendered when enabled",
    "editor opens and the day panels hide",
    "grid painted by the bundle (13-class header + cells)",
    "save/cancel/add actions un-hidden",
    "add-subject appends one palette block",
    "add-subject uppercases the code",
    "cell selection is marked",
    "subject lands in the selected slot",
    "remove button clears the cell",
    "ONE POST per Save (bundle owns it, timetable.js stood down)",
    "editor closes after a successful save",
    "server holds the saved slot after reload",
    "reopened editor shows the saved slot (round trip)",
    "saved custom subject is in the palette",
    "the save is in the edit log",
    "history panel rendered an entry",
    "cancel closes the editor",
    "cancel did NOT save the pending change",
    "archived: no edit entry point",
    "archived: save API still 403",
]


def _run_timetable_edit_dut(editor_servers):
    enabled, archived = editor_servers
    os.environ["DATA_DIR"] = enabled.data_dir
    os.environ["SCOPE_FEATURES"] = "all"

    import tests._seed as seed_mod

    seed_mod.seed(with_payload=False)
    TOK = seed_mod.mint_token()

    from playwright.sync_api import sync_playwright

    BASE = enabled.base

    if True:
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx = b.new_context(viewport={"width": 1440, "height": 900})
            ctx.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE}])
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: _RESULTS.append((f"pageerror: {e}", False, "")))

            pg.goto(BASE + "/", wait_until="networkidle")
            pg.click("#tab-timetable-tab")
            pg.wait_for_selector("#tab-timetable", state="visible")
            pg.wait_for_function("() => !!window.__osrmTimetableEditorBound", timeout=15000)

            # tt-open-editor
            _RESULTS.append(("bundle published the editor bridge",
                             pg.evaluate("typeof window.__osrmTimetableEditor === 'function'"), ""))
            _RESULTS.append(("bundle ACTUALLY bound the editor (timetable.js did NOT)",
                             pg.evaluate("!!window.__osrmTimetableEditorBound"), ""))
            _RESULTS.append(("edit entry point rendered when enabled",
                             pg.locator("#tt-edit-btn").count() == 1, ""))

            pg.click("#tt-edit-btn")
            pg.wait_for_selector("#tt-editor", state="visible")
            pg.wait_for_selector(".tt-grid-cell", state="visible")
            _RESULTS.append(("editor opens and the day panels hide",
                             pg.locator("#tab-timetable-view").is_hidden(), ""))
            _RESULTS.append(("grid painted by the bundle (13-class header + cells)",
                             pg.locator(".tt-grid-cell").count() == 35
                             and pg.locator(".tt-grid-header .tt-grid-time").count() == 7, ""))
            _RESULTS.append(("save/cancel/add actions un-hidden",
                             all(not pg.locator(f"#{i}").is_hidden()
                                 for i in ("tt-save-btn", "tt-cancel-btn", "tt-add-subject-btn")), ""))

            # tt-add-subject
            palette_before = pg.locator(".tt-subject-block").count()
            pg.click("#tt-add-subject-btn")
            pg.wait_for_selector("#add-subject-modal[open]")
            pg.fill("#subj-code", "zz9001")
            pg.fill("#subj-name", "Dut Subject")
            pg.click("#subj-confirm-btn")
            pg.wait_for_timeout(200)
            _RESULTS.append(("add-subject appends one palette block",
                             pg.locator(".tt-subject-block").count() == palette_before + 1, ""))
            _RESULTS.append(("add-subject uppercases the code",
                             pg.locator('.tt-subject-block[data-code="ZZ9001"]').count() == 1, ""))

            # selection + place (tt-open-editor / palette)
            TARGET = "Thursday-5"
            cell = pg.locator(f'.tt-grid-cell[data-key="{TARGET}"]')
            cell.click()
            _RESULTS.append(("cell selection is marked",
                             cell.evaluate("n => n.classList.contains('tt-cell-sel')"), ""))
            pg.locator('.tt-subject-block[data-code="ZZ9001"]').click()
            pg.wait_for_timeout(150)
            cell_code = cell.locator(".cell-code")
            _RESULTS.append(("subject lands in the selected slot",
                             cell_code.inner_text() == "ZZ9001",
                             cell_code.inner_text() if cell_code.count() else "empty"))

            # tt-cell-remove
            cell.locator(".cell-remove").click()
            pg.wait_for_timeout(120)
            _RESULTS.append(("remove button clears the cell",
                             cell.locator(".cell-code").count() == 0, ""))
            # put it back: this is what must be saved
            cell.click()
            pg.locator('.tt-subject-block[data-code="ZZ9001"]').click()
            pg.wait_for_timeout(120)

            # tt-save: exactly ONE POST, then it is on the server
            posts = []
            pg.on("request", lambda r: posts.append(r.url)
                  if r.url.endswith("/api/timetable") and r.method == "POST" else None)
            with pg.expect_response(lambda r: r.url.endswith("/api/timetable") and r.request.method == "POST"):
                pg.click("#tt-save-btn")
            pg.wait_for_timeout(500)
            _RESULTS.append(("ONE POST per Save (bundle owns it, timetable.js stood down)",
                             len(posts) == 1, f"posts={len(posts)}"))
            _RESULTS.append(("editor closes after a successful save",
                             pg.locator("#tt-editor").is_hidden(), ""))

            # persistence: the slot SURVIVES A RELOAD
            pg.reload(wait_until="networkidle")
            pg.click("#tab-timetable-tab")
            pg.wait_for_selector("#tab-timetable", state="visible")
            pg.wait_for_timeout(400)

            api = ctx.request.get(BASE + "/api/timetable").json()
            _RESULTS.append(("server holds the saved slot after reload",
                             (api.get("slots") or {}).get(TARGET, {}).get("code") == "ZZ9001",
                             json.dumps((api.get("slots") or {}).get(TARGET))))

            pg.click("#tt-edit-btn")
            pg.wait_for_selector(".tt-grid-cell", state="visible")
            _RESULTS.append(("reopened editor shows the saved slot (round trip)",
                             pg.locator(f'.tt-grid-cell[data-key="{TARGET}"] .cell-code').inner_text() == "ZZ9001", ""))
            _RESULTS.append(("saved custom subject is in the palette",
                             pg.locator('.tt-subject-block[data-code="ZZ9001"]').count() == 1, ""))

            # tt-edit-history
            hist = ctx.request.get(BASE + "/api/timetable/history").json()
            _RESULTS.append(("the save is in the edit log",
                             bool(hist.get("entries")), str(len(hist.get("entries") or []))))
            _RESULTS.append(("history panel rendered an entry",
                             pg.locator("#tt-history-list").inner_text().strip() != ""
                             and "Could not load" not in pg.locator("#tt-history-list").inner_text(), ""))

            # tt-close-editor: cancel discards, it does not save
            cell2 = pg.locator('.tt-grid-cell[data-key="Friday-2"]')
            cell2.click()
            pg.locator('.tt-subject-block[data-code="ZZ9001"]').click()
            pg.wait_for_timeout(120)
            pg.click("#tt-cancel-btn")
            pg.wait_for_timeout(300)
            _RESULTS.append(("cancel closes the editor",
                             pg.locator("#tt-editor").is_hidden(), ""))
            after = ctx.request.get(BASE + "/api/timetable").json()
            _RESULTS.append(("cancel did NOT save the pending change",
                             not ((after.get("slots") or {}).get("Friday-2")),
                             json.dumps((after.get("slots") or {}).get("Friday-2"))))

            ctx.close()
            b.close()

    # archived default: the editor must stay gone
    BASE2 = archived.base
    if True:
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx = b.new_context(viewport={"width": 1440, "height": 900})
            ctx.add_cookies([{"name": "srm_session", "value": TOK, "url": BASE2}])
            pg = ctx.new_page()
            pg.goto(BASE2 + "/", wait_until="networkidle")
            pg.click("#tab-timetable-tab")
            pg.wait_for_selector("#tab-timetable", state="visible")
            pg.wait_for_timeout(300)
            _RESULTS.append(("archived: no edit entry point",
                             pg.locator("#tt-edit-btn").count() == 0, ""))
            r = ctx.request.post(BASE2 + "/api/timetable",
                                 data='{"slots": {}, "custom_subjects": []}',
                                 headers={"Content-Type": "application/json"})
            _RESULTS.append(("archived: save API still 403",
                             r.status == 403, str(r.status)))
            ctx.close()
            b.close()


@pytest.fixture(scope="module")
def flow(editor_servers):
    _RESULTS.clear()
    _run_timetable_edit_dut(editor_servers)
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