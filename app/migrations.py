"""Versioned database migration system for OneSRM.

Usage:
    from migrations import migrate_db
    migrate_db(conn)  # runs all pending migrations

Adding a new migration:
    from migrations import migration

    @migration(version=15, description="add exam_scores column")
    def m015_exam_scores(conn):
        conn.execute("ALTER TABLE users ADD COLUMN exam_scores TEXT DEFAULT '[]'")
"""
import hashlib
import logging
import sqlite3
import time
from typing import Callable

log = logging.getLogger("onesrm.migrations")

_registry: list[dict] = []


def migration(version: int, description: str):
    """Decorator to register a migration function.

    Duplicate versions are rejected AT REGISTRATION, not at apply time: the
    apply loop runs each fn(conn) BEFORE recording it, so a collision would
    execute both DDLs, record only the first, then abort boot on the
    schema_version PRIMARY KEY — leaving the schema ahead of its own version
    table. Two parallel agents picking the same N is the normal way this
    happens, so the guard has to be free (no DDL) and loud.
    """
    def decorator(fn: Callable[[sqlite3.Connection], None]):
        for m in _registry:
            if m["version"] == version:
                raise ValueError(
                    f"duplicate migration version {version}: "
                    f"{m['description']!r} vs {description!r} — "
                    f"two branches allocated the same number; renumber one "
                    f"to max(version)+1 and re-run"
                )
        _registry.append({"version": version, "description": description, "fn": fn})
        return fn
    return decorator


def _ensure_version_table(conn: sqlite3.Connection):
    conn.execute("""CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL DEFAULT (datetime('now')),
        description TEXT NOT NULL,
        duration_ms INTEGER NOT NULL DEFAULT 0
    )""")
    conn.commit()


def _current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()
    return row[0] if row else 0


def migrate_db(conn: sqlite3.Connection):
    """Run all pending migrations. Called once at startup."""
    _ensure_version_table(conn)
    current = _current_version(conn)
    pending = [m for m in sorted(_registry, key=lambda m: m["version"]) if m["version"] > current]

    if not pending:
        log.info("db.schema version=%d — no pending migrations", current)
        return

    log.info("db.schema version=%d — %d migration(s) pending", current, len(pending))

    for m in pending:
        v, desc, fn = m["version"], m["description"], m["fn"]
        t0 = time.monotonic()
        try:
            log.info("db.migrate apply version=%d desc='%s'", v, desc)
            fn(conn)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            conn.execute(
                "INSERT INTO schema_version(version, description, duration_ms) VALUES(?,?,?)",
                (v, desc, elapsed_ms))
            conn.commit()
            log.info("db.migrate done version=%d desc='%s' duration_ms=%d", v, desc, elapsed_ms)
        except Exception:
            log.exception("db.migrate FAILED version=%d desc='%s'", v, desc)
            raise

    final = _current_version(conn)
    log.info("db.schema version=%d — all migrations complete", final)


# ── Migrations ──────────────────────────────────────────────────────

@migration(version=6, description="portal_sessions table (scraper session cache, separate from web-auth cookies)")
def m006_portal_sessions(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS portal_sessions(
        netid TEXT PRIMARY KEY,
        cookies_json TEXT NOT NULL,
        created INTEGER NOT NULL
    )""")

@migration(version=7, description="cold_fetch timestamp on users (hot/cold split)")
def m007_cold_fetch(conn):
    # audit 2026-09-27: narrow — only swallow 'duplicate column name'
    # (re-running an applied ALTER). 'no such table' must fail loudly:
    # swallowing it let a fresh DB record version=7 with no users/cookies.
    try:
        conn.execute("ALTER TABLE users ADD COLUMN cold_fetch INTEGER DEFAULT 0")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise

@migration(version=8, description="exam_schedule_json on users (leaked end-sem schedule probe)")
def m008_exam_schedule(conn):
    # probe: ScribeInner iden=1 accepts ANY hdnExamMonth/Year -> end-sem dates
    # before official release. ALTER-only like m002/m004/m007 — the versioned
    # registry runs every pending migration on fresh DBs too (verified: probe run
    # applied 1,2,3,4,6,7 on an empty DATA_DIR).
    try:
        conn.execute("ALTER TABLE users ADD COLUMN exam_schedule_json TEXT DEFAULT '[]'")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise

@migration(version=10, description="component_tags (IE-1/IE-2 confirmations, class-scoped)")
def m010_component_tags(conn):
    # key = class_key|course|component — NO netid: one student's confirmation
    # applies to the whole class (year/branch/section, not semester). role
    # 'none' is a confirmed refusal of the derived guess; raw_max is then NULL.
    conn.execute("""CREATE TABLE IF NOT EXISTS component_tags(
        tag_key TEXT PRIMARY KEY,
        role TEXT NOT NULL,
        raw_max REAL,
        scaled_max REAL NOT NULL,
        confirmed_by TEXT,
        updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')))""")

@migration(version=11, description="web push: subscriptions, sent log, rate/receipt events")
def m011_push(conn):
    # Integer epochs everywhere; no strftime defaults (portable SQL — this
    # feature must move to Postgres/libSQL on Vercel without a rewrite).
    # push_sent_log's unique key IS the idempotency guarantee: claim via
    # ON CONFLICT DO NOTHING + rowcount, only the claimer sends.
    conn.execute("""CREATE TABLE IF NOT EXISTS push_subscriptions(
        id INTEGER PRIMARY KEY,
        netid TEXT NOT NULL,
        endpoint TEXT NOT NULL UNIQUE,
        p256dh TEXT NOT NULL,
        auth TEXT NOT NULL,
        lead_minutes INTEGER NOT NULL DEFAULT 10,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL,
        last_success_at INTEGER,
        last_status TEXT,
        fail_count INTEGER NOT NULL DEFAULT 0,
        ua_label TEXT DEFAULT '')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS push_sent_log(
        id INTEGER PRIMARY KEY,
        subscription_id INTEGER NOT NULL,
        local_date TEXT NOT NULL,
        block_start INTEGER NOT NULL,
        subject_code TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'claimed',
        attempts INTEGER NOT NULL DEFAULT 1,
        claimed_at INTEGER NOT NULL,
        http_status INTEGER,
        sent_at INTEGER,
        UNIQUE(subscription_id, local_date, block_start, subject_code))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS push_events(
        id INTEGER PRIMARY KEY,
        netid TEXT,
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        data_json TEXT DEFAULT '')""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_push_sent_status ON push_sent_log(status, block_start)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_push_events_lookup ON push_events(kind, netid, created_at)")

@migration(version=1, description="base users/cookies tables")
def m001_base(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS users(
        netid TEXT PRIMARY KEY,
        password TEXT NOT NULL,
        attendance_json TEXT,
        last_fetch INTEGER DEFAULT 0
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cookies(
        token TEXT PRIMARY KEY,
        netid TEXT NOT NULL,
        created INTEGER NOT NULL
    )""")

@migration(version=2, description="add personal_details_json, photo_b64 to users")
def m002_personal(conn):
    for col in ("personal_details_json TEXT", "photo_b64 TEXT"):
        try:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col}")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

@migration(version=3, description="add timetable tables")
def m003_timetable(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS timetable_groups (
        id INTEGER PRIMARY KEY, group_key TEXT UNIQUE NOT NULL,
        program TEXT, batch INTEGER, semester INTEGER, section TEXT,
        created_at INTEGER DEFAULT (strftime('%s','now')),
        updated_at INTEGER DEFAULT (strftime('%s','now')))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS timetable_slots (
        id INTEGER PRIMARY KEY,
        group_id INTEGER NOT NULL REFERENCES timetable_groups(id) ON DELETE CASCADE,
        day TEXT NOT NULL, period INTEGER NOT NULL,
        subject_code TEXT, subject_name TEXT, location TEXT DEFAULT '',
        UNIQUE(group_id, day, period))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS timetable_subjects (
        id INTEGER PRIMARY KEY,
        group_id INTEGER NOT NULL REFERENCES timetable_groups(id) ON DELETE CASCADE,
        code TEXT NOT NULL, name TEXT NOT NULL, credits INTEGER DEFAULT 0,
        is_custom INTEGER DEFAULT 0, UNIQUE(group_id, code))""")

@migration(version=4, description="add marks_json, subjects_json to users")
def m004_marks(conn):
    for col in ("marks_json TEXT DEFAULT '[]'", "subjects_json TEXT DEFAULT '{}'"):
        try:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col}")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

@migration(version=15, description="official timetable: source on timetable_slots, official_times/tt_fetched_at on timetable_groups")
def m015_official_timetable(conn):
    # ALTER-only like m013 — the versioned registry runs on fresh DBs too.
    # source: 'official' (portal formId 10 sync) | 'manual' (archived editor /
    # legacy import); NULL on pre-existing rows = manual (back-compat). It is a
    # provenance stamp only: rendering precedence lives at group level via
    # official_times/_tt_grid (UNIQUE(group_id,day,period) = one source at a
    # time per group, so no reader needs to consult this column).
    # official_times = the portal's RAW per-period time row (pre-offset) so the
    # offset can be re-derived or zeroed without refetching.
    for stmt in (
        "ALTER TABLE timetable_slots ADD COLUMN source TEXT",
        "ALTER TABLE timetable_groups ADD COLUMN official_times TEXT DEFAULT ''",
        "ALTER TABLE timetable_groups ADD COLUMN tt_fetched_at INTEGER DEFAULT 0",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise


@migration(version=13, description="faculty_map_json (subject->teacher map, harvested from MidSemFeedback)")
def m013_faculty_map(conn):
    # ALTER-only like m002/m004/m008 — the versioned registry runs every
    # pending migration on fresh DBs too. Keyed by subject NAME (the feedback
    # form's subject select carries only opaque subject_ids + names, no codes).
    try:
        conn.execute("ALTER TABLE users ADD COLUMN faculty_map_json TEXT DEFAULT '{}'")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise

@migration(version=16, description="fb_open on users (mid-sem feedback window availability, learned per cold sync)")
def m016_fb_open(conn):
    # ALTER-only like m013 (idempotent on re-run). DEFAULT 1 = optimistic:
    # existing users keep today's behaviour (CTA visible) until their next
    # cold sync learns the real window state (closed -> 0, open -> 1); any
    # other harvest failure preserves the stored value.
    try:
        conn.execute("ALTER TABLE users ADD COLUMN fb_open INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise

@migration(version=17, description="cookies.token stored as sha256 hex digest (existing raw rows hashed in place)")
def m017_hash_cookie_tokens(conn):
    # v1.20.3: the DB stops holding usable session tokens — a leaked
    # srm.db yields digests, not live sessions. Rows are hashed HERE, in
    # Python, so every pre-deploy session survives the migration (the
    # browser keeps the raw copy; reads hash the presented value to match).
    # migrate_db runs fn + the schema_version row in one transaction, so a
    # crash mid-loop rolls the whole migration back — never half-applied.
    rows = conn.execute("SELECT token FROM cookies").fetchall()
    for r in rows:
        tok = r[0]  # position works for both plain tuples and sqlite3.Row
        conn.execute("UPDATE cookies SET token=? WHERE token=?",
                     (hashlib.sha256(tok.encode()).hexdigest(), tok))

@migration(version=14, description="push: per-type notification prefs (notify_reminders, notify_exams)")
def m014_push_type_prefs(conn):
    # ALTER-only like m002/m004/m008/m013 (idempotent on re-run). Defaults 1
    # keep every existing subscriber exactly as talkative as before.
    for col in ("notify_reminders", "notify_exams"):
        try:
            conn.execute(f"ALTER TABLE push_subscriptions ADD COLUMN {col} INTEGER NOT NULL DEFAULT 1")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

@migration(version=19, description="captcha_seen (sha256 of every CAPTCHA image the solver got right — pacing + accuracy, no image, no netid)")
def m019_captcha_seen(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS captcha_seen (
        hash TEXT PRIMARY KEY,
        ts INTEGER NOT NULL DEFAULT (strftime('%s','now')),
        source TEXT NOT NULL DEFAULT 'http')""")

@migration(version=12, description="usage_events (in-app telemetry: event counts per day, no PII)")
def m012_usage_events(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS usage_events (
        id INTEGER PRIMARY KEY,
        ts INTEGER NOT NULL DEFAULT (strftime('%s','now')),
        day TEXT NOT NULL,
        user TEXT NOT NULL DEFAULT '',
        event TEXT NOT NULL,
        target TEXT DEFAULT '',
        detail TEXT DEFAULT '')""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_day_event ON usage_events(day, event)")

@migration(version=9, description="timetable_edit_log (who edited the shared timetable, when, what changed)")
def m009_timetable_edit_log(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS timetable_edit_log (
        id INTEGER PRIMARY KEY,
        group_id INTEGER NOT NULL REFERENCES timetable_groups(id) ON DELETE CASCADE,
        editor_netid TEXT NOT NULL,
        editor_name TEXT DEFAULT '',
        created_at INTEGER DEFAULT (strftime('%s','now')),
        changes_json TEXT NOT NULL DEFAULT '[]')""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tt_edit_log_group ON timetable_edit_log(group_id, id)")

@migration(version=18, description="SCOPE session + cold data on users (scope_sid bearer, scope_studentid, scope_json, scope_fetched_at)")
def m018_scope_session(conn):
    # ALTER-only like m013/m016 (idempotent on re-run) - the versioned
    # registry runs every pending migration on fresh DBs too.
    # scope_sid is a RECOVERABLE bearer token (used on every SCOPE call, so
    # it cannot be hashed like the cookies tokens of m017); same threat
    # model as the already-plaintext users.password column - a DB leak
    # exposes scope sessions until a re-login rotates them. Deliberate,
    # documented in SECURITY.md terms by the foundation PR.
    for col in ("scope_sid TEXT", "scope_studentid TEXT",
                "scope_json TEXT DEFAULT '{}'", "scope_fetched_at INTEGER DEFAULT 0"):
        try:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col}")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

@migration(version=20, description="portal_fees_json (the portal's own fee page, formId 72 — replaces the SCOPE op the backend stopped publishing)")
def m020_portal_fees(conn):
    # ALTER-only and idempotent like m013/m016/m018. The SCOPE backend removed
    # getStudentExamFeesDetails on 2026-11-30 (live WSDL: 45 ops, only
    # getFeeDetails left among the fee calls). StudentFeePayment.jsp carries
    # the same money fields, so the dues authority moves to the portal.
    try:
        conn.execute("ALTER TABLE users ADD COLUMN portal_fees_json TEXT DEFAULT '[]'")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise

@migration(version=21, description="helper_cache (shared Helper-tab resources: thehelpers catalog + per-subject payloads)")
def m021_helper_cache(conn):
    # Shared, NOT per-student: the catalog and the per-subject payloads are the
    # same for every user, so one cache serves all. `key` namespaces the rows
    # ("catalog:thehelpers" / "subject:<source>:<id>").
    conn.execute("""CREATE TABLE IF NOT EXISTS helper_cache (
        key TEXT PRIMARY KEY,
        data TEXT NOT NULL,
        fetched_at INTEGER NOT NULL DEFAULT 0)""")

@migration(version=22, description="faculty directory mirror: shared srmup records, field history, community rooms and taught subjects")
def m021_faculty(conn):
    # Shared, not per-user: one sweep serves every account, so the tab works
    # for a student who has never synced the portal. `srmup_present=0` is how
    # a record the upstream stopped listing survives instead of being deleted
    # (README's contract: our copy never loses data the source drops).
    conn.execute("""CREATE TABLE IF NOT EXISTS faculty (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id TEXT UNIQUE,
        slug TEXT UNIQUE,
        name TEXT NOT NULL DEFAULT '',
        name_norm TEXT NOT NULL DEFAULT '',
        designation TEXT NOT NULL DEFAULT '',
        department TEXT NOT NULL DEFAULT '',
        department_code TEXT NOT NULL DEFAULT '',
        official_email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        profile_photo TEXT NOT NULL DEFAULT '',
        detail_url TEXT NOT NULL DEFAULT '',
        profile_json TEXT NOT NULL DEFAULT '',
        profile_fetched_at INTEGER NOT NULL DEFAULT 0,
        srmup_present INTEGER NOT NULL DEFAULT 1,
        srmup_gone_since INTEGER,
        first_seen INTEGER NOT NULL DEFAULT 0,
        last_seen INTEGER NOT NULL DEFAULT 0,
        views INTEGER NOT NULL DEFAULT 0,
        last_viewed INTEGER)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_faculty_name ON faculty(name_norm)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_faculty_dept ON faculty(department_code)")
    conn.execute("""CREATE TABLE IF NOT EXISTS faculty_field_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
        field TEXT NOT NULL,
        old_value TEXT NOT NULL DEFAULT '',
        new_value TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        observed_at INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ffh_person"
                 " ON faculty_field_history(faculty_id, observed_at)")
    conn.execute("""CREATE TABLE IF NOT EXISTS faculty_rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
        room TEXT NOT NULL,
        block TEXT NOT NULL DEFAULT '',
        netid TEXT NOT NULL,
        created_at INTEGER NOT NULL DEFAULT 0,
        retracted INTEGER NOT NULL DEFAULT 0,
        UNIQUE(faculty_id, room, block, netid))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_frooms_person"
                 " ON faculty_rooms(faculty_id, retracted)")
    conn.execute("""CREATE TABLE IF NOT EXISTS faculty_taught (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
        subject_name TEXT NOT NULL,
        subject_code TEXT NOT NULL DEFAULT '',
        branch TEXT NOT NULL DEFAULT '',
        semester_cycle TEXT NOT NULL DEFAULT '',
        netid TEXT NOT NULL,
        created_at INTEGER NOT NULL DEFAULT 0,
        retracted INTEGER NOT NULL DEFAULT 0,
        UNIQUE(faculty_id, subject_name, semester_cycle, netid))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ftaught_person"
                 " ON faculty_taught(faculty_id, semester_cycle)")
    conn.execute("""CREATE TABLE IF NOT EXISTS faculty_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT '')""")


@migration(version=23, description="feature_clocks_json on users (when each served payload last materialized from fresh portal data)")
def m023_feature_clocks(conn):
    # Per-feature materialization clock. `last_fetch` is the sync's own commit
    # time, so a sync that KEPT stored marks (preserve-if-empty) advanced it
    # while the served marks stayed days old - the served freshness was a lie.
    # One JSON object {"attendance_json": ts, "marks_json": ts,
    # "portal_fees_json": ts}, advanced only for the columns this sync wrote
    # from fresh data. A row written before this migration has '{}', which the
    # readers report as `unknown` - never backfilled from a guess.
    try:
        conn.execute("ALTER TABLE users ADD COLUMN feature_clocks_json TEXT NOT NULL DEFAULT '{}'")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise


@migration(version=24, description="profile_attempt_at on faculty (detail retry throttle, separate from the last-good profile_fetched_at)")
def m024_faculty_detail_attempt(conn):
    # A failed detail fetch used to advance `profile_fetched_at`, so the clock
    # the profile page renders as "last updated" was really a retry throttle:
    # a 404 stamped it and the CV under it stayed months old. The throttle gets
    # its own column; `profile_fetched_at` now only moves when a profile is
    # actually stored.
    #
    # An older row whose clock is not backed by a stored profile can only have
    # been stamped by that failure path - 30 days of "fetched" with nothing
    # stored. Its freshness is unknown, not fresh, so it is reset to 0 and
    # becomes due again. A row WITH a blob keeps its clock: that one is backed
    # by real data.
    try:
        conn.execute("ALTER TABLE faculty ADD COLUMN profile_attempt_at INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise
    conn.execute("UPDATE faculty SET profile_fetched_at=0"
                 " WHERE profile_fetched_at<>0 AND profile_json=''")
