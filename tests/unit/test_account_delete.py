"""POST /api/account/delete — schema-driven residue suite.

Every table/column of the live schema that can hold a netid is discovered via
PRAGMA table_info, seeded with the fabricated netid zz9999, deleted through the
real endpoint, then scanned for residue. A simulated later migration proves
the detector catches a column the deleter does not cover.
"""
from types import SimpleNamespace

import pytest

NETID = "zz9999"   # fabricated — the repo is public (AGENTS.md)
OTHER = "xx0001"   # control account: must survive the delete untouched
IRREGULAR = {"user", "confirmed_by", "tag_key"}


def all_tables(c):
    return [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def netid_columns(c):
    """Every (table, column) of the live schema that can hold a netid."""
    out = []
    for table in all_tables(c):
        for col in c.execute('PRAGMA table_info("%s")' % table):
            name = col[1]
            if "netid" in name.lower() or name.lower() in IRREGULAR:
                out.append((table, name))
    return out


def scan_hits(c, cols):
    """[(table, column, rows)] still carrying the fabricated netid."""
    hits = []
    for table, col in cols:
        n = c.execute(
            'SELECT COUNT(*) FROM "%s" WHERE "%s" LIKE ?' % (table, col),
            ("%" + NETID + "%",)).fetchone()[0]
        if n:
            hits.append((table, col, n))
    return hits


def broad_cols(c):
    return [(t, col[1]) for t in all_tables(c)
            for col in c.execute('PRAGMA table_info("%s")' % t)]


def backfill(c, cols, covered):
    """Seed one production-shaped netid row per discovered-but-uncovered
    (table, column), so a future migration's netid column is observable."""
    for table, col in sorted({tc for tc in cols if tc not in covered}):
        val = f"net:{NETID}|21A|IE-1" if (table, col) == ("component_tags", "tag_key") else NETID
        info = c.execute('PRAGMA table_info("%s")' % table).fetchall()
        names, vals = [], []
        for _, name, typ, notnull, default, pk in info:
            if name == col:
                names.append(name)
                vals.append(val)
            elif (notnull and default is None) or (pk and "INT" not in (typ or "").upper()):
                names.append(name)
                vals.append(1 if "INT" in (typ or "").upper() else
                            (0.0 if "REAL" in (typ or "").upper() else "seed"))
        sql = 'INSERT OR IGNORE INTO "%s" (%s) VALUES (%s)' % (
            table, ",".join('"%s"' % n for n in names), ",".join("?" * len(vals)))
        c.execute(sql, vals)
    c.commit()


def seed_realistic(c, day):
    """Production-shaped rows for both accounts + shared rows the delete
    must NOT touch (shared timetable groups, class-scoped tags)."""
    import time

    for net in (NETID, OTHER):
        c.execute("INSERT OR REPLACE INTO users(netid, password) VALUES(?, 'pw')", (net,))
        c.execute("INSERT INTO portal_sessions(netid, cookies_json, created) VALUES(?, '[]', ?)",
                  (net, int(time.time())))
        c.execute("""INSERT INTO push_subscriptions(netid, endpoint, p256dh, auth, created_at)
                     VALUES(?, ?, 'dh', 'au', ?)""",
                  (net, f"https://push.example/{net}", int(time.time())))
        sub = c.execute("SELECT id FROM push_subscriptions WHERE endpoint=?",
                        (f"https://push.example/{net}",)).fetchone()[0]
        c.execute("""INSERT INTO push_sent_log(subscription_id, local_date, block_start,
                     subject_code, status, claimed_at) VALUES(?, ?, 0, '21A', 'sent', ?)""",
                  (sub, day, int(time.time())))
        c.execute("INSERT INTO push_events(netid, kind, key, created_at) VALUES(?, 'receipt', 'k', ?)",
                  (net, int(time.time())))
        c.execute("INSERT INTO usage_events(day, user, event) VALUES(?, ?, 'page_view')", (day, net))
    cur = c.execute("""INSERT INTO timetable_groups(group_key, program, batch, semester, section)
                       VALUES('2025|CSE|3|A', 'CSE', 2025, 3, 'A')""")
    gid = cur.lastrowid
    c.execute("INSERT INTO timetable_slots(group_id, day, period, subject_code) VALUES(?, 'Monday', 1, '21A')",
              (gid,))
    c.execute("""INSERT INTO timetable_edit_log(group_id, editor_netid, editor_name, changes_json)
                 VALUES(?, ?, 'Aarav Mehta', '[]')""", (gid, NETID))
    c.execute("""INSERT INTO component_tags(tag_key, role, raw_max, scaled_max, confirmed_by)
                 VALUES('2025|CSE|3|A|21A|IE-1', 'IE-1', 50.0, 50.0, ?)""", (OTHER,))
    c.execute("""INSERT INTO component_tags(tag_key, role, raw_max, scaled_max, confirmed_by)
                 VALUES('2025|CSE|3|A|21A|IE-1b', 'IE-1', 50.0, 50.0, ?)""", (NETID,))
    c.execute("""INSERT INTO component_tags(tag_key, role, raw_max, scaled_max, confirmed_by)
                 VALUES(?, 'IE-2', 60.0, 60.0, ?)""", (f"net:{NETID}|21A|IE-2", NETID))
    c.commit()


def count(c, sql, *args):
    return c.execute(sql, args).fetchone()[0]


@pytest.fixture
def seeded(app):
    """Seed both accounts + sessions, including the legacy raw-token row."""
    import time

    A = app
    day = time.strftime("%Y-%m-%d")
    c = A.db()
    seed_realistic(c, day)
    A.make_session_token(OTHER)
    tok1 = A.make_session_token(NETID)
    A.make_session_token(NETID)
    c.execute("INSERT INTO cookies(token, netid, created) VALUES('legacy-raw-token', ?, ?)",
              (NETID, int(time.time())))
    c.commit()
    cookie_rows = count(c, "SELECT COUNT(*) FROM cookies WHERE netid=?", NETID)
    cols = netid_columns(c)
    c.close()
    return SimpleNamespace(A=A, day=day, tok1=tok1, cookie_rows=cookie_rows, cols=cols)


@pytest.fixture
def deleted(seeded):
    """Run the real delete once and capture its auth log line."""
    import logging

    A = seeded.A
    cl = A.app.test_client()
    cl.set_cookie("srm_session", seeded.tok1)
    A._delete_attempts.pop(NETID, None)

    class Cap(logging.Handler):
        def __init__(self):
            super().__init__()
            self.recs = []

        def emit(self, record):
            self.recs.append(record)

    cap = Cap()
    A.log_auth.addHandler(cap)
    try:
        response = cl.post("/api/account/delete")
    finally:
        A.log_auth.removeHandler(cap)
    deletes = [rec for rec in cap.recs if rec.getMessage() == "account delete ok"]
    return SimpleNamespace(**vars(seeded), client=cl, response=response, deletes=deletes)


def test_discovery_every_known_netid_column(app):
    c = app.db()
    try:
        cols = netid_columns(c)
    finally:
        c.close()
    expected = {("users", "netid"), ("cookies", "netid"), ("portal_sessions", "netid"),
                ("push_subscriptions", "netid"), ("push_events", "netid"),
                ("timetable_edit_log", "editor_netid"), ("usage_events", "user"),
                ("component_tags", "confirmed_by"), ("component_tags", "tag_key")}
    assert expected <= set(cols), f"missing={sorted(expected - set(cols))} found={len(cols)}"


def test_seed_three_cookie_rows(seeded):
    assert seeded.cookie_rows == 3, f"rows={seeded.cookie_rows}"


def test_seed_every_discovered_column_holds_netid(seeded):
    c = seeded.A.db()
    try:
        cols_now = netid_columns(c)
        covered = {tc for tc in cols_now
                   if count(c, 'SELECT COUNT(*) FROM "%s" WHERE "%s" LIKE ?' % tc,
                            "%" + NETID + "%")}
        backfill(c, cols_now, covered)
        unseeded = [(t, col) for t, col in netid_columns(c)
                    if count(c, 'SELECT COUNT(*) FROM "%s" WHERE "%s" LIKE ?' % (t, col),
                             "%" + NETID + "%") == 0]
    finally:
        c.close()
    assert not unseeded, f"unseeded={unseeded}"


def test_login_required(app):
    r = app.app.test_client().post("/api/account/delete")
    assert r.status_code == 302 and r.headers.get("Location", "").endswith("/login"), \
        f"{r.status_code} {r.headers.get('Location')}"


def test_get_is_405(app):
    r = app.app.test_client().get("/api/account/delete")
    assert r.status_code == 405, str(r.status_code)


def test_rate_limited_nothing_deleted(seeded):
    import time

    A = seeded.A
    cl = A.app.test_client()
    cl.set_cookie("srm_session", seeded.tok1)
    A._delete_attempts[NETID] = [time.time()] * 3
    try:
        r = cl.post("/api/account/delete")
    finally:
        A._delete_attempts.pop(NETID, None)
    c = A.db()
    try:
        still = count(c, "SELECT COUNT(*) FROM users WHERE netid=?", NETID)
    finally:
        c.close()
    assert r.status_code == 429 and r.get_json().get("ok") is False and still == 1, \
        f"status={r.status_code} ok={r.get_json().get('ok')} users={still}"


def test_one_auth_log_line_with_counts(deleted):
    kv = getattr(deleted.deletes[0], "kv", {}) if deleted.deletes else {}
    assert len(deleted.deletes) == 1 and deleted.response.status_code == 200 \
        and deleted.response.get_json().get("ok") is True \
        and "users=1" in str(kv.get("counts", "")) \
        and "cookies=3" in str(kv.get("counts", "")), \
        f"lines={len(deleted.deletes)} status={deleted.response.status_code} counts={kv.get('counts')}"


def test_every_contract_table_erased(deleted):
    c = deleted.A.db()
    try:
        gone = {
            "users": count(c, "SELECT COUNT(*) FROM users WHERE netid=?", NETID),
            "cookies (digest rows)": count(c, "SELECT COUNT(*) FROM cookies WHERE netid=?", NETID),
            "cookies (legacy raw token)": count(
                c, "SELECT COUNT(*) FROM cookies WHERE token='legacy-raw-token'"),
            "portal_sessions": count(c, "SELECT COUNT(*) FROM portal_sessions WHERE netid=?", NETID),
            "push_subscriptions": count(
                c, "SELECT COUNT(*) FROM push_subscriptions WHERE netid=?", NETID),
            "push_sent_log (NETID's sent row gone, OTHER's stays)": (
                0 if count(c, "SELECT COUNT(*) FROM push_sent_log") == 1 else 1),
            "push_events (receipts)": count(c, "SELECT COUNT(*) FROM push_events WHERE netid=?", NETID),
            "usage_events": count(c, "SELECT COUNT(*) FROM usage_events WHERE user=?", NETID),
            "timetable_edit_log": count(
                c, "SELECT COUNT(*) FROM timetable_edit_log WHERE editor_netid=?", NETID),
            "component_tags (per-student key)": count(
                c, "SELECT COUNT(*) FROM component_tags WHERE tag_key LIKE 'net:' || ? || '|%'", NETID),
        }
    finally:
        c.close()
    assert all(v == 0 for v in gone.values()), str({k: v for k, v in gone.items() if v})


def test_shared_rows_stay_and_attribution_scrubbed(deleted):
    c = deleted.A.db()
    try:
        shared = {
            "timetable_groups": count(c, "SELECT COUNT(*) FROM timetable_groups"),
            "timetable_slots": count(c, "SELECT COUNT(*) FROM timetable_slots"),
            "component_tags shared rows": count(
                c, "SELECT COUNT(*) FROM component_tags WHERE tag_key LIKE '2025|CSE|3|A|%'"),
            "shared tag confirmed_by scrubbed": count(
                c, "SELECT COUNT(*) FROM component_tags WHERE tag_key='2025|CSE|3|A|21A|IE-1b' "
                   "AND confirmed_by='' AND role='IE-1'"),
        }
    finally:
        c.close()
    assert shared == {"timetable_groups": 1, "timetable_slots": 1,
                      "component_tags shared rows": 2,
                      "shared tag confirmed_by scrubbed": 1}, str(shared)


def test_control_account_untouched(deleted):
    c = deleted.A.db()
    try:
        other_rows = {
            "users": count(c, "SELECT COUNT(*) FROM users WHERE netid=?", OTHER),
            "cookies": count(c, "SELECT COUNT(*) FROM cookies WHERE netid=?", OTHER),
            "portal_sessions": count(c, "SELECT COUNT(*) FROM portal_sessions WHERE netid=?", OTHER),
            "push_subscriptions": count(
                c, "SELECT COUNT(*) FROM push_subscriptions WHERE netid=?", OTHER),
            "push_events": count(c, "SELECT COUNT(*) FROM push_events WHERE netid=?", OTHER),
            "usage_events": count(c, "SELECT COUNT(*) FROM usage_events WHERE user=?", OTHER),
            "component_tags confirmed_by": count(
                c, "SELECT COUNT(*) FROM component_tags WHERE confirmed_by=?", OTHER),
        }
    finally:
        c.close()
    assert all(v == 1 for v in other_rows.values()), str(other_rows)


def test_residue_zero_in_discovered_columns(deleted):
    c = deleted.A.db()
    try:
        hits = scan_hits(c, netid_columns(c))
    finally:
        c.close()
    assert not hits, str(hits)


def test_residue_zero_in_every_column(deleted):
    c = deleted.A.db()
    try:
        hits = scan_hits(c, broad_cols(c))
    finally:
        c.close()
    assert not hits, str(hits)


def test_replay_after_delete_redirects_to_login(deleted):
    deleted.client.set_cookie("srm_session", deleted.tok1)
    r = deleted.client.post("/api/account/delete")
    assert r.status_code == 302 and r.headers.get("Location", "").endswith("/login"), \
        f"{r.status_code} {r.headers.get('Location')}"


def test_detector_catches_future_netid_column(deleted):
    c = deleted.A.db()
    try:
        c.execute("ALTER TABLE usage_events ADD COLUMN future_netid TEXT DEFAULT ''")
        c.execute("INSERT INTO usage_events(day, user, event, future_netid) VALUES(?, '', 'simulated', ?)",
                  (deleted.day, NETID))
        c.commit()
        future = scan_hits(c, [tc for tc in netid_columns(c) if tc[1] == "future_netid"])
    finally:
        c.close()
    assert future == [("usage_events", "future_netid", 1)], str(future)


def test_simulated_migration_cleanup_broad_sweep_zero(deleted):
    c = deleted.A.db()
    try:
        c.execute("ALTER TABLE usage_events ADD COLUMN future_netid TEXT DEFAULT ''")
        c.execute("INSERT INTO usage_events(day, user, event, future_netid) VALUES(?, '', 'simulated', ?)",
                  (deleted.day, NETID))
        c.commit()
        c.execute("DELETE FROM usage_events WHERE event='simulated'")
        c.execute("ALTER TABLE usage_events DROP COLUMN future_netid")
        c.commit()
        final = scan_hits(c, broad_cols(c))
    finally:
        c.close()
    assert not final, str(final)