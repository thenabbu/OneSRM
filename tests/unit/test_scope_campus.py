"""Campus tab suite — shape-driven SCOPE parsers, self-hiding cards, gates.

Checks (mission contract):
  - envelope parser: every alive-empty fixture (Error + message, Success +
    "No data found") -> [] with no exception; real Data (JSON string, list,
    dict) -> rows; garbage -> [] (never a 500).
  - defensive row renderer: a synthetic placement list with 4 unknown keys
    renders ALL of its values with no KeyError — unit level and through the
    real template; keyword detection for title/company/status/date/id, and
    the notification field detection on the documented names
    (notificationId/notificationtitle/notificationdate/notificationtime)
    plus the unknown-key fallback.
  - feature gates: each slug off -> its card absent; all off -> no tab
    registration (rendered HTML carries no tab-campus panel, no navbar
    button, no dock entry); an alive-empty scope -> same hidden navbar.

The eight captured scope_campus fixtures live in tests/fixtures/scope_campus/.
The app module is imported through the conftest `app` fixture, so the DB and
secret live in the per-test isolated DATA_DIR; the fabricated netid is seeded
per test.
"""
import json
import time
from pathlib import Path

import pytest

from app.scope import ops as OPS
from app.views.campus import campus_view, kv_rows, line_row, rows

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "scope_campus"
NETID = "zz9999"                               # fabricated — repo is public
PERSONAL = {"Program": "B.Tech", "Batch": "2025", "Semester": "III SEMESTER",
            "Section": "A", "Student Name": "Test Student"}

# synthetic season payload (MARKED SYNTHETIC — no live SCOPE data exists)
SYNTHETIC = {
    "getStudentAllOfferedJobs": {"Status": "Success", "Data": json.dumps([
        {"jobTitle": "SDE Intern", "companyName": "Acme Corp", "status": "Open",
         "appliedDate": "12-10-2026", "jobId": "J1", "stipend": "25000",
         "unknownField": "kept-in-details"}])},
    "getLibraryTransaction": {"Status": "Success", "Data": json.dumps([
        {"bookTitle": "Clean Code", "issueDate": "01-10-2026",
         "returnDate": "15-10-2026", "bookId": "B77"}])},
    "getHostelDetails": {"Status": "Success",
                         "Data": json.dumps({"roomNo": "412", "blockName": "C"})},
    "getTransportDetails": {"Status": "Success",
                            "Data": json.dumps({"routeNumber": "SRM-1", "stopName": "Gate 2"})},
    "getViewNotificationListJson": {"Status": "Success", "Data": json.dumps([
        {"notificationId": "9", "notificationtitle": "Older notice",
         "notificationdate": "01-10-2026", "notificationtime": "09:00"},
        {"notificationId": "7", "notificationtitle": "Newer notice",
         "notificationdate": "14-10-2026", "notificationtime": "11:30"}])},
}
SYNTHETIC_AS_SYNC = {k: {"data": v, "ts": 1} for k, v in SYNTHETIC.items()}


def fx(name):
    """A captured alive-empty fixture payload (tests/fixtures/scope_campus)."""
    return json.loads((FIXTURES / f"{name}.txt").read_text())


@pytest.fixture
def seeded(app):
    """The isolated DB with the fabricated user; the token its browser holds."""
    c = app.db()
    c.execute("""INSERT OR REPLACE INTO users(netid, password, personal_details_json,
                 last_fetch, scope_json, scope_fetched_at)
                 VALUES(?,?,?,?,?,?)""",
              (NETID, "x", json.dumps(PERSONAL), int(time.time()), "{}", 0))
    c.commit()
    c.close()
    return app, app.make_session_token(NETID)


def set_scope(app, scope):
    c = app.db()
    c.execute("UPDATE users SET scope_json=? WHERE netid=?",
              (json.dumps(scope), NETID))
    c.commit()
    c.close()


def GET(app, token):
    cl = app.app.test_client()
    cl.set_cookie("srm_session", token)
    return cl.get("/campus").get_data(as_text=True)


# ── envelope parser ────────────────────────────────────────────────────────
def test_alive_empty_fixtures_parse_to_empty():
    for name in ("library", "hostel", "transport", "notifications",
                 "placement-jobs", "placement-required", "placement-reject-reasons",
                 "placement-resumes"):
        got = rows(fx(name))
        assert got == [], f"{name} -> {got!r}"


def test_real_envelope_shapes_parse():
    envelope = {"Status": "Success", "Message": "ok",
                "Data": json.dumps([{"a": 1}, {"b": 2}])}
    assert [sorted(r) for r in rows(envelope)] == [["a"], ["b"]]
    assert rows({"Status": "Success", "Data": [{"a": 1}]}) == [{"a": 1}]
    assert rows({"Status": "Success", "Data": {"room": "412"}}) == [{"room": "412"}]
    assert rows([{"a": 1}, "junk", None]) == [{"a": 1}]


def test_garbage_never_raises():
    for junk in (None, 0, 3.5, True, "", "not json", '{"a":', {"Data": "oops"},
                 {"Status": "Error"}):
        assert rows(junk) == [], f"{junk!r} -> {rows(junk)!r}"


# ── defensive row renderer ─────────────────────────────────────────────────
def test_unknown_keys_keep_every_value(seeded, monkeypatch):
    app, token = seeded
    synthetic = [{"zebraCount": "1", "quokka": "2", "flux": "3", "note": "4"}]
    view = campus_view({"getStudentAllOfferedJobs": synthetic}, {"placement"})
    r = view["cards"][0]["rows"][0]
    kept = [r["title"]] + [v for _, v in r["extras"]]
    assert set(kept) == {"1", "2", "3", "4"}, r
    # and through the real template: every value still in the HTML
    set_scope(app, {"getStudentAllOfferedJobs": synthetic})
    monkeypatch.setenv("SCOPE_FEATURES", "placement")
    html = GET(app, token)
    for v in ("1", "2", "3", "4"):
        assert f">{v}<" in html, f"value {v} missing from render"


def test_placement_field_detection():
    r = line_row(json.loads(SYNTHETIC["getStudentAllOfferedJobs"]["Data"])[0])
    assert r["title"] == "SDE Intern", r
    assert r["sub"] == "Acme Corp", r
    assert r["badge"] == "Open", r
    assert "12-10-2026" in r["meta"] and "J1" in r["meta"] and "25000" in r["meta"], r
    assert ("unknownField", "kept-in-details") in r["extras"], r


def test_notification_field_detection_and_fallback():
    rows_doc = [json.loads(SYNTHETIC["getViewNotificationListJson"]["Data"])[0]]
    r = line_row(rows_doc[0], meta_pred=lambda k: "date" in k or "time" in k)
    assert r["title"] == "Older notice", r
    assert r["meta"] == "01-10-2026 · 09:00", r
    assert ("notificationId", "9") in r["extras"], r
    # fallback: unknown key names still surface every value, no KeyError
    fb = line_row({"headline": "Title here", "stamp": "14-10-2026", "blob": "<x>"})
    assert fb["title"] == "Title here" and fb["extras"], fb
    assert {v for _, v in fb["extras"]} >= {"14-10-2026", "<x>"}, fb


def test_kv_rows_humanise_labels():
    pairs = rows({"Status": "Success", "Data": json.dumps({"roomNo": "412",
                                                           "blockName": "C",
                                                           "emptyField": ""})})
    got = kv_rows(pairs[0])
    assert got == [("Room No", "412"), ("Block Name", "C")], got


# ── cards, ordering, newest-first ──────────────────────────────────────────
def test_cards_in_contract_order():
    view = campus_view(SYNTHETIC_AS_SYNC, {"placement", "library", "campus"})
    titles = [c["title"] for c in view["cards"]]
    assert titles == ["Placement", "Library", "Hostel & transport", "Notifications"], titles
    assert view["show"] is True


def test_notifications_newest_first():
    view = campus_view(SYNTHETIC_AS_SYNC, {"campus"})
    card = next(c for c in view["cards"] if c["title"] == "Notifications")
    titles = [r["title"] for r in card["rows"]]
    assert titles == ["Newer notice", "Older notice"], titles


def test_rendered_full_tab_carries_every_value(seeded, monkeypatch):
    app, token = seeded
    set_scope(app, SYNTHETIC_AS_SYNC)
    monkeypatch.setenv("SCOPE_FEATURES", "all")
    html = GET(app, token)
    assert 'id="tab-campus"' in html and 'id="tab-campus-tab"' in html
    assert 'data-tab="campus"' in html          # mobile dock entry too
    for title in ("Placement", "Library", "Hostel &amp; transport", "Notifications"):
        assert f"<h3 class=\"text-base font-semibold\">{title}</h3>" in html, title
    for v in ("SDE Intern", "Acme Corp", "kept-in-details", "Clean Code", "B77",
              "412", "SRM-1", "Gate 2", "Newer notice", "Older notice"):
        assert v in html, f"{v!r} missing"
    i, j = html.find("Newer notice"), html.find("Older notice")
    assert 0 < i < j, "notifications not newest-first in the render"


# ── default gate ───────────────────────────────────────────────────────────
def test_campus_slugs_are_default_off(seeded, monkeypatch):
    """Untouched env -> the tab is dark for every user.

    navya 2026-10-19: keep the feature, ship it off. The three slugs stay
    implemented (FEATURES) but must not ride DEFAULT_FEATURES until the
    portal operation mapping is worked out - opt in via SCOPE_FEATURES.
    """
    app, token = seeded
    default = set(OPS.DEFAULT_FEATURES.split(","))
    assert not ({"placement", "library", "campus"} & default), sorted(default)
    assert {"placement", "library", "campus"} <= set(OPS.FEATURES)  # still shipped
    monkeypatch.delenv("SCOPE_FEATURES", raising=False)   # the real user default
    assert campus_view(SYNTHETIC_AS_SYNC, OPS.enabled_features())["show"] is False
    set_scope(app, SYNTHETIC_AS_SYNC)                    # seasonal payloads present
    html = GET(app, token)                               # and no env opt-in:
    assert 'id="tab-campus"' not in html, "campus tab rendered under defaults"
    assert 'data-tab="campus"' not in html, "campus dock entry rendered"
    set_scope(app, {})
    # one explicit slug is enough to bring exactly its card back
    monkeypatch.setenv("SCOPE_FEATURES", "library")
    titles = [c["title"] for c in campus_view(SYNTHETIC_AS_SYNC,
                                              OPS.enabled_features())["cards"]]
    assert titles == ["Library"], titles


# ── feature gates ──────────────────────────────────────────────────────────
def test_each_slug_off_hides_only_its_card():
    want = {"placement": "Placement", "library": "Library", "campus": "Hostel & transport"}
    for slug, title in want.items():
        feats = {"placement", "library", "campus"} - {slug}
        titles = [c["title"] for c in campus_view(SYNTHETIC_AS_SYNC, feats)["cards"]]
        assert title not in titles, f"{slug} off still renders {title}: {titles}"
        if slug == "campus":   # campus slug owns two cards (hostel+transport, notes)
            assert "Notifications" not in titles, titles
        assert titles, f"{slug} off emptied the whole tab"


def test_all_features_off_registers_no_tab(seeded, monkeypatch):
    app, token = seeded
    assert campus_view(SYNTHETIC_AS_SYNC, set())["show"] is False
    set_scope(app, SYNTHETIC_AS_SYNC)
    monkeypatch.setenv("SCOPE_FEATURES", "off")
    html = GET(app, token)
    assert 'id="tab-campus"' not in html, "tab registered with every slug off"
    assert 'data-tab="campus"' not in html, "dock entry registered with every slug off"


def test_alive_empty_scope_hides_the_tab(seeded, monkeypatch):
    app, token = seeded
    set_scope(app, {op: {"data": fx(name), "ts": 1} for op, name in (
        ("getStudentAllOfferedJobs", "placement-jobs"),
        ("getLibraryTransaction", "library"),
        ("getHostelDetails", "hostel"),
        ("getTransportDetails", "transport"),
        ("getViewNotificationListJson", "notifications"))})
    monkeypatch.setenv("SCOPE_FEATURES", "all")   # every slug ON, payload alive-empty
    html = GET(app, token)
    assert 'id="tab-campus"' not in html, "alive-empty scope must hide the tab"
    assert 'data-tab="campus"' not in html
    for leak in ("No data found", "No Library Transactions", "Error while fetching"):
        assert leak not in html, f"alive-empty message leaked into the UI: {leak}"


# ── island props (P6.7) ────────────────────────────────────────────────────
def test_island_mount_and_props_block(seeded, monkeypatch):
    """The mount rides #tab-campus itself (no wrapper) and its inert block
    validates as the payload contract.ts parses — for BOTH card shapes."""
    import re as _re

    from app.views import campus_island
    from app.views.campus import campus_view as _cv

    app, token = seeded
    set_scope(app, SYNTHETIC_AS_SYNC)
    monkeypatch.setenv("SCOPE_FEATURES", "placement,library,campus")
    html = GET(app, token)
    # JS-off: the server still paints every card, and the mount is the node itself
    assert 'id="tab-campus" role="tabpanel"' in html, "panel id gone"
    assert 'data-island="campus" data-props="#island-campus"' in html
    assert '<script type="application/json" id="island-campus">' in html
    # both shapes reach the template
    for chrome in ('font-mono text-sm text-base-content', 'badge badge-outline badge-sm',
                   '>Details<'):
        assert chrome in html, chrome

    payload = campus_island.props(_cv(SYNTHETIC_AS_SYNC, {"placement", "library", "campus"}))
    titles = [c["title"] for c in payload["cards"]]
    assert titles == ["Placement", "Library", "Hostel & transport", "Notifications"], titles
    assert "rows" in payload["cards"][0] and "kv" not in payload["cards"][0]
    assert "kv" in payload["cards"][2] and "rows" not in payload["cards"][2]
    assert payload["cards"][2]["kv"][0] == {"label": "Hostel", "pairs": [["Room No", "412"], ["Block Name", "C"]]}
    # every value the template printed is in the payload the island will paint
    block = _re.search(r'id="island-campus">(.*?)</script>', html).group(1)
    assert block == json.dumps(payload, separators=(",", ":"))

    # cards: [] when the tab hides — the island never sees a shape the template did not
    assert campus_island.props({"show": False, "cards": []}) == {"cards": []}
    # '<' is escaped so a payload value can never unbalance the script block
    assert r"\u003c" in campus_island.block({"cards": [], "x": "<"})