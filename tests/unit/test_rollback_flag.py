"""P10.1 / W9.2 rollback flag — PREACT_ISLANDS, proven in BOTH directions.

Contract: the boot flag (AppConfig.preact_islands, env PREACT_ISLANDS) gates
ONLY the island module tag. Default is ON — PREACT_ISLANDS unset must still
hydrate, or the whole migration silently dies in prod. Off = stop hydrating;
the server-rendered panels are the app (no 500, no blank page).

Why this file is a MATRIX and not one route: the flag is read in exactly one
place (`{% if preact_islands %}` in app/templates/partials/theme.html), so a
single-route proof of `/attendance` says nothing about the other eight panels
— a panel whose rollback path quietly kept a second island alive, or one that
stopped including the shared partial, would still pass. Every authenticated
route is rendered in BOTH positions and the two bodies are compared directly:
they must differ ONLY by the module tag.

Self-contained: temp DATA_DIR, seeded user, minted session. No server, no
network, no portal.
"""
import hashlib
import json
import re
import time

import pytest

# fabricated netid only — the repo is public (AGENTS.md)
NETID = "zz9999"
TOKEN = "rollback-test-token"     # raw cookie; the DB stores its sha256 (migration 17)
ISLAND = 'type="module"'          # the island module tag; no other module tag exists

# Every authenticated route that renders a panel. `/campus`, `/academics` and
# `/fees` 404 when their feature has no rows, so seed_features() turns those on
# with synthetic rows (marked as such in its own docstring).
ROUTES = ["/", "/attendance", "/timetable", "/marks", "/campus",
          "/academics", "/fees", "/settings"]


def make_config(dirpath, **kw):
    from app.config import AppConfig

    return AppConfig(data_dir=dirpath, db_path=f"{dirpath}/srm.db",
                     secret_path=f"{dirpath}/secret", prewarm_ocr=False, **kw)


def seed_features(app_obj, A):
    """Populate scope_json so the three row-gated tabs render real rows.

    MARKED SYNTHETIC — no live SCOPE data exists here. Values are wrapped the
    way the sync writes them ({data, ts}); the shapes are the ones
    tests/unit/test_scope_campus.py already drives through the real parsers.
    Without this, /campus, /academics and /fees answer 404 and this
    matrix would silently shrink back to five routes.
    """
    # Payload shapes follow the suites that already own each parser
    # (test_scope_campus / test_scope_academics / test_scope_fees), so a shape
    # drift upstream breaks those files first and this one second.
    scope = {
        # ── campus ──
        "getHostelDetails": {"roomNo": "412", "blockName": "C"},
        "getViewNotificationListJson": [{"notificationId": "N1",
                                         "notificationtitle": "Synthetic notice",
                                         "notificationdate": "01-10-2026",
                                         "notificationtime": "09:00"}],
        # ── placement (the /campus placement card) ──
        "getStudentAllOfferedJobs": [{"jobTitle": "SDE Intern", "companyName": "Acme Corp",
                                      "status": "Open", "appliedDate": "12-10-2026",
                                      "jobId": "J1"}],
        # ── /fees: the ##-joined rows the parser splits ──
        "getFeeDetails": [{"feedetails": "Tuition Fees##200000.00##200000.00"
                                         "##13-Aug-2025##2025-2026##0"},
                          {"feedetails": "Exam Fees##3150.00##3150.00"
                                         "##24-Sep-2026##2026-2027##0"}],
        # ── /academics: one released exam row registers the tab ──
        "getExamDetails": [{"result": "Pass", "grade": "O", "semester": "3",
                            "monthyear": "NOV 2026", "subjectcode": "21CSC201J",
                            "credit": "4", "subjectdesc": "DATA STRUCTURES"}],
    }
    now = int(time.time())
    with app_obj.app_context():
        c = A.db()
        c.execute("UPDATE users SET scope_json=?, scope_fetched_at=? WHERE netid=?",
                  (json.dumps({k: {"data": v, "ts": now} for k, v in scope.items()}),
                   now, NETID))
        c.commit()
        c.close()


def seed_user(app_obj, A):
    """users row for NETID so every panel renders real server-side rows."""
    att = {"courses": [
        {"code": "21CSC201J", "description": "DATA STRUCTURES",
         "max_hours": "40", "attended": "30", "absent": "10"},
        {"code": "21CSC202J", "description": "DBMS",
         "max_hours": "40", "attended": "20", "absent": "20"}],
        "period": {"from": "20/Jul/2026", "to": "13/Oct/2026"}, "monthly": []}
    personal = {"name": "Fabricated Student", "program": "CSE Cloud Computing",
                "batch": 2025, "semester": 3, "section": "A"}
    with app_obj.app_context():
        c = A.db()
        c.execute("""INSERT OR REPLACE INTO users(netid, password, personal_details_json,
                     attendance_json, last_fetch) VALUES(?,?,?,?,?)""",
                  (NETID, "pw", json.dumps(personal), json.dumps(att), int(time.time())))
        c.execute("DELETE FROM cookies WHERE token=?",
                  (hashlib.sha256(TOKEN.encode()).hexdigest(),))
        c.execute("INSERT INTO cookies(token,netid,created) VALUES(?,?,?)",
                  (hashlib.sha256(TOKEN.encode()).hexdigest(), NETID, int(time.time())))
        c.commit()
        c.close()
    seed_features(app_obj, A)


def render(app_obj, path="/attendance"):
    cl = app_obj.test_client()
    cl.set_cookie("srm_session", TOKEN)
    r = cl.get(path)
    return r.status_code, r.get_data(as_text=True)


def boot(A, data_dir, **kw):
    from app.app import create_app

    app_obj = create_app(make_config(data_dir, **kw))
    seed_user(app_obj, A)
    return app_obj


# ── 1) config parsing: the default can never be OFF ──────────────────────
@pytest.mark.parametrize("value,want", [
    (None, True),
    ("0", False),
    ("1", True),
    ("off", False),
    ("", True),     # empty = unset
], ids=["unset", "zero", "one", "off", "empty"])
def test_preact_islands_env_parsing(monkeypatch, value, want):
    from app.config import AppConfig

    if value is None:
        monkeypatch.delenv("PREACT_ISLANDS", raising=False)
    else:
        monkeypatch.setenv("PREACT_ISLANDS", value)
    assert AppConfig.from_env().preact_islands is want


# ── 2) every route, BOTH directions ──────────────────────────────────────
@pytest.fixture
def matrix(app, tmp_path, monkeypatch):
    """Boot once per flag position; render every route in both."""
    monkeypatch.setenv("SCOPE_FEATURES", "all")  # row-gated tabs reachable
    on = boot(app, str(tmp_path / "on"))          # default: unset -> island hydrates
    off = boot(app, str(tmp_path / "off"), preact_islands=False)
    bodies = {}
    for route in ROUTES:
        bodies[route] = (render(on, route), render(off, route))
    return bodies


def test_flag_on_every_route(matrix):
    for route, ((code_on, html_on), (_code_off, _html_off)) in matrix.items():
        assert code_on == 200, f"{route}: {code_on}"
        assert ISLAND in html_on, f"{route}: {html_on.count(ISLAND)} module tag(s)"
        assert "/static/dist/assets/" in html_on, route


def test_flag_off_every_route(matrix):
    for route, ((_code_on, _html_on), (code_off, html_off)) in matrix.items():
        assert code_off == 200, f"{route}: {code_off}"
        assert ISLAND not in html_off, f"{route}: {html_off.count(ISLAND)} module tag(s)"
        assert len(html_off) > 2000, f"{route}: {len(html_off)} bytes"
        assert "<html" in html_off.lower() and "</html>" in html_off.lower(), route
        assert not any(n in html_off for n in ("dash.js", "timetable.js", "pull.js",
                                               "drag-drop-touch.js")), route
        # gaze.js was a standalone served script from the house port; the gaze
        # driver is now blobatar/gaze inside the module bundle, so push.js is the
        # only KEEP script left with its own <script src>. Its continued presence
        # is what proves the rollback did not gut the client layer wholesale.
        assert "push.js" in html_off and "gaze.js" not in html_off, route


def _normalise(html):
    # Two clocks are legitimately allowed to vary (the two boots are seconds
    # apart) and are normalised away: the epoch, and the rendered
    # "YYYY-MM-DD HH:MM:SS" the sync caption and its JSON block print. Blank
    # lines the removed tag leaves behind are dropped too.
    return re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", "DT",
                  re.sub(r"\d{9,}", "TS", re.sub(
                      r'<script type="module"[^>]*></script>', "", html,
                  ))).replace("\n", "")


def test_both_directions_identical_without_module_tag(matrix):
    for route, ((_code_on, html_on), (_code_off, html_off)) in matrix.items():
        assert _normalise(html_on) == _normalise(html_off), \
            f"{route}: {len(html_on)} vs {len(html_off)} bytes"


# ── 3) /attendance detail: server-rendered rows in BOTH directions ───────
def test_attendance_server_rendered_rows(matrix):
    (_code_on, html_on), (_code_off, html_off) = matrix["/attendance"]
    rows = html_off.count('class="att-subj"')
    assert rows == 2, f"{rows} att-subj cells"
    assert "Data Structures" in html_off and "Dbms" in html_off
    # flag ON: the same 2 rows are painted server-side too (no blank flash)
    assert html_on.count('class="att-subj"') == 2, \
        f'{html_on.count(chr(34) + "att-subj" + chr(34))} att-subj cells'


# ── 4) mount points survive OFF; only the loader is gated ────────────────
def test_island_mount_points_survive_off(matrix):
    # A `data-island` div is inert markup the server paints. Dropping it under
    # OFF would change the page itself — the "silently degrades" failure A2
    # forbids.
    mounts_off = sum(html_off.count('data-island="')
                     for _on, (_code, html_off) in matrix.values())
    mounts_on = sum(html_on.count('data-island="')
                    for (_code, html_on), _off in matrix.values())
    assert mounts_off > 0 and mounts_off == mounts_on, \
        f"{mounts_off} off vs {mounts_on} on over {len(ROUTES)} routes"