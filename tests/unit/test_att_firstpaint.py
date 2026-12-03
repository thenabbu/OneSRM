"""First-paint gate for the Absences card — no stale card during a scope sync.

The bug this pins: the dashboard only knows the Detailed (hourwise) grid once
getHourwiseAttendance is stored, so a first login — or any visit whose blob is
older than the 30 min hot TTL — rendered the OLD monthly "Absences" card (hours
missed per date) for the whole sync wait and then swapped it under the user on
the post-sync refresh. Users reported having to pull-to-refresh to get the new
view; the real cause is that the pre-sync render is a *different card*, not a
slow one.

Contract pinned here:
  - state 'stale' / 'running' -> the Absences block is emitted inside a
    `data-scope-pending` wrapper carrying `hidden` (painted by nobody), so the
    user never sees the OLD card while a sync is in flight.
  - state 'complete' with hourwise stored -> Detailed attendance renders and no
    Absences wrapper is emitted at all (unchanged behaviour).
  - SCOPE off ('off') -> the wrapper carries no `hidden` class: the card is
    today's card, exactly as a non-SCOPE deployment shipped it.
  - the client poll budget covers a real cold sync (was 45 x 4s ~ 4 min and
    gave up silently while the server was still working).

Self-contained: temp DATA_DIR, seeded row + minted cookie, no server, no
network, fabricated netid (repo is public).
"""
import json
import re
import time
from pathlib import Path

import pytest

NETID = "zz9999"                      # fabricated — repo is public

ATT = {
    "courses": [{"code": "21CSC201J", "description": "DATA STRUCTURES AND ALGORITHMS",
                 "max_hours": "46", "attended": "45", "absent": "1"}],
    "period": {"from": "20/Jul/2026", "to": "13/Oct/2026"},
    "monthly": [{"month": "OCT / 2026", "present": "19", "absent": "5",
                 "od_present": "0", "od_absent": "0", "ml": "0"}],
    "daily_absent": {"OCT / 2026": [{"date": "01-10-2026", "hours": "1"}]},
}
PERSONAL = {"Program": "Computer Science and Engineering Cloud Computing [B.Tech]",
            "Batch": "2025", "Semester": "III SEMESTER", "Section": "A"}
# two rows so the grid has a real month; shape follows getHourwiseAttendance
HOURWISE = {"data": [{"attendancedate": "02-Nov-2026", "h1": "P", "h2": "P", "h3": "A"},
                     {"attendancedate": "30-Oct-2026", "h1": "P", "h2": "A"}],
            "ts": 1760000000}


@pytest.fixture
def client(app, isolated_data_dir):
    import sqlite3

    def seed(scope_json, fetched_at):
        c = sqlite3.connect(app.DB_PATH)
        c.execute("""INSERT OR REPLACE INTO users(netid, password, personal_details_json,
                     attendance_json, last_fetch, scope_json, scope_fetched_at)
                     VALUES(?,?,?,?,?,?,?)""",
                  (NETID, "pw", json.dumps(PERSONAL), json.dumps(ATT),
                   int(time.time()), json.dumps(scope_json), fetched_at))
        # the hourwise join needs the group's timetable or it self-hides
        gk = app._group_key(PERSONAL)
        c.execute("""INSERT OR IGNORE INTO timetable_groups(group_key, program, batch, semester, section)
                     VALUES(?, 'CSE Cloud Computing', 2025, 3, 'A')""", (gk,))
        gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
        c.execute("DELETE FROM timetable_slots WHERE group_id=?", (gid,))
        for day in ("Monday", "Saturday"):
            for p in range(1, 4):
                c.execute("""INSERT INTO timetable_slots(group_id, day, period, subject_code, subject_name)
                             VALUES(?,?,?,?,?)""", (gid, day, p, "21CSC201J", "DATA STRUCTURES"))
        c.commit()
        c.close()

    def html(features=None, monkeypatch=None):
        if features is None:
            monkeypatch.delenv("SCOPE_FEATURES", raising=False)
        else:
            monkeypatch.setenv("SCOPE_FEATURES", features)
        cl = app.app.test_client()
        cl.set_cookie("srm_session", app.make_session_token(NETID))
        return cl.get("/attendance").get_data(as_text=True)

    return seed, html


def _wrapper_class(html):
    """The class list on the data-scope-pending wrapper, or None when absent."""
    m = re.search(r'<div data-scope-pending class="([^"]*)"', html)
    return None if m is None else m.group(1)


def test_stale_hides_old_absences_card(client, monkeypatch):
    # a fresh login: blob empty -> state 'stale', hourwise absent -> the server
    # WOULD render the Absences card; it must be marked hidden instead.
    seed, html = client
    seed({}, 0)
    body = html(monkeypatch=monkeypatch)
    assert 'data-scope-sync="stale"' in body, "expected a stale body marker"
    assert "<div class=\"att-h\">Absences</div>" in body, "card missing from markup"
    cls = _wrapper_class(body)
    assert cls is not None, "Absences wrapper [data-scope-pending] not emitted"
    assert "hidden" in cls.split(), f"old card NOT hidden while stale (class={cls!r})"


def test_complete_renders_detailed_and_drops_old_card(client, monkeypatch):
    seed, html = client
    seed({"getHourwiseAttendance": HOURWISE}, int(time.time()))
    body = html(monkeypatch=monkeypatch)
    assert 'id="hourwise-months"' in body, "Detailed attendance grid missing"
    assert _wrapper_class(body) is None, "Absences card rendered alongside hourwise"


def test_scope_off_leaves_todays_card_untouched(client, monkeypatch):
    seed, html = client
    seed({}, 0)
    body = html("off", monkeypatch)
    assert 'data-scope-sync="off"' in body, "expected an off body marker"
    cls = _wrapper_class(body)
    assert cls is not None, "wrapper missing with SCOPE off"
    assert "hidden" not in cls.split(), \
        f"SCOPE off must render today's card (class={cls!r})"


def test_poll_budget_covers_a_real_cold_sync():
    # W5.4: this read app/static/dash.js. The poll moved to web/src/data/
    # userActions.ts (startScopePoll) and its budget is exported there, so the
    # numbers are read from the module that ships them — and the file that used
    # to hold them is asserted gone, or this check would silently stop meaning
    # anything.
    repo = Path(__file__).resolve().parent.parent.parent
    assert not (repo / "app" / "static" / "dash.js").exists(), "dash.js is deleted (W5.4)"
    src = (repo / "web" / "src" / "data" / "userActions.ts").read_text()
    m = re.search(r"SCOPE_MAX_TRIES\s*=\s*(\d+)", src)
    assert m, "SCOPE_MAX_TRIES not found in userActions.ts poll"
    tries = int(m.group(1))
    fast = int(re.search(r"SCOPE_DELAY_MS\s*=\s*(\d+)", src).group(1)) / 1000
    slow = int(re.search(r"SCOPE_SLOW_DELAY_MS\s*=\s*(\d+)", src).group(1)) / 1000
    # 4s cadence, 8s once it backs off: the worst case must beat a measured
    # 27-31s cold sync by a wide margin (a 45-try cap was ~4 min and lost).
    worst_s = (10 * fast) + ((tries - 10) * slow)
    assert worst_s >= 900, f"poll gives up after {worst_s}s — too short for a cold sync"