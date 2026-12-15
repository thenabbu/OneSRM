"""Health and metrics endpoints: /healthz and /internal/metrics.

Extracted from app/app.py (facade pump, cycle F). Split from the push routes
they sit next to, because these describe the PROCESS and the DB — not the push
feature — and a future metrics change should not touch push code.

/internal/metrics authenticates with the X-Metrics-Token secret header
(METRICS_SECRET, 600-mode secret file; ops stack in ops/observability).
"""
import hmac
import logging
import os
import threading
import time

from flask import request

from . import db as dbmod
from . import metrics
from .config import _flag
from .db import ping
from .faculty import store as faculty_store
from .logging_setup import log_with_kv
from .state import _rate_lock

log_http = logging.getLogger("onesrm.http")


def _db_path():
    """The live DB path. app.DB_PATH is a mutable global (tests repoint it), so
    read it from the facade at call time rather than importing a copy."""
    from .app import DB_PATH
    return DB_PATH
from .views.attendance import _bare

log_metrics = logging.getLogger("onesrm.metrics")


METRICS_HEADER = "X-Metrics-Token"

def healthz():
    """Container healthcheck probe: DB round-trip only.

    No session, no portal contact — a probe that touched the portal would
    spend login attempts and log noise every interval (the 2026-10-07 audit
    found healthcheck traffic was 86% of onesrm.log). The compose
    healthcheck and scripts/post_deploy.sh both point here; _log_request
    demotes it to DEBUG alongside the Python-urllib UA for the same reason.
    Body stays two words: it is served through the tunnel too.
    """
    try:
        ping()
    except Exception as exc:            # pragma: no cover - failure arm below
        log_with_kv(log_http, logging.ERROR, "healthz failed", error=type(exc).__name__)
        return {"status": "error"}, 503
    return {"status": "ok"}


CAPTCHA_HEADER = "X-Captcha-Token"
CAPTCHA_DIR = "/app/data/captcha-dataset"   # same volume, host-visible path


def _captcha_token_ok():
    """Same fail-closed contract as internal_metrics, DIFFERENT secret
    (CAPTCHA_SECRET): the harness that reads images must never hold the
    metrics token, and vice versa."""
    secret = os.environ.get("CAPTCHA_SECRET", "").strip()
    got = request.headers.get(CAPTCHA_HEADER, "")
    try:
        ok = hmac.compare_digest(got.encode("utf-8"), secret.encode("utf-8"))
    except UnicodeEncodeError:
        ok = False
    return bool(secret) and ok


def internal_captcha_capture():
    """The one entry point for copies outside the login path.

    Two uses, both behind CAPTCHA_SECRET:
      GET  -> {"ok", "enabled": CAPTCHA_DATASET, "dir", "count", "size_bytes"}
      POST {"image_b64", "text", "ext"} -> {"ok", "path"} — writes one labelled
              pair into the dataset dir. Deliberately does NOT go through
              captcha_dataset.write() so it still works with the toggle off
              (a collector harvesting on another host may want that).

    Dir/limit guards copied from captcha_dataset (MAX_FILES, no traversal in
    `text`, ext whitelist) — this route writes to disk on request, so it
    validates its own input instead of trusting the caller.
    """
    if not _captcha_token_ok():
        return _bare(401, "captcha auth failed — secret missing or wrong")
    import base64 as _b64

    from . import captcha_dataset as cds
    if request.method == "GET":
        out = {"ok": True, "enabled": cds.enabled()}
        for folder in ("success", "failed"):
            d = cds.dataset_dir(folder)
            count = size = 0
            try:
                for _r, _dd, files in os.walk(d):
                    count += len(files)
                    for f in files:
                        try:
                            size += os.path.getsize(os.path.join(_r, f))
                        except OSError:
                            pass
            except OSError:
                pass
            out[folder] = {"dir": d, "count": count, "size_bytes": size}
        return out, 200
    body = request.get_json(silent=True) or {}
    text = body.get("text") if isinstance(body.get("text"), str) else ""
    img_b64 = body.get("image_b64") if isinstance(body.get("image_b64"), str) else ""
    ext = body.get("ext") if isinstance(body.get("ext"), str) else "png"
    folder = body.get("folder") if isinstance(body.get("folder"), str) else "success"
    if folder not in ("success", "failed"):
        return _bare(400, "folder must be success or failed")
    if ext not in ("png", "jpg", "gif", "svg", "webp") or not cds.safe_name(text) or not img_b64:
        return _bare(400, "text, image_b64 and a whitelisted ext are required")
    try:
        raw = _b64.b64decode(img_b64, validate=True)
    except Exception:
        return _bare(400, "image_b64 is not valid base64")
    if len(raw) > 256 * 1024:
        return _bare(413, "image too large")
    # One writer, one sanitiser, one containment check — cds.write owns the
    # path handling, so this route can never drift from the login path (and
    # there is exactly one place that has to be path-injection-safe).
    path = cds.write(raw, text, ext, folder=folder)
    if not path:
        return _bare(507, "not written — dataset full, duplicate, or empty name")
    return {"ok": True, "path": path}, 200


def internal_metrics():
    """In-process sync/portal counters as Prometheus text (app/metrics.py).

    Same auth contract as /internal/push/tick: METRICS_SECRET unset -> the
    endpoint is OFF; wrong/missing/non-ASCII header -> bare 401 with nothing
    to probe (hmac.compare_digest over UTF-8 bytes, fail closed)."""
    secret = os.environ.get("METRICS_SECRET", "").strip()
    got = request.headers.get(METRICS_HEADER, "")
    try:
        tok_ok = hmac.compare_digest(got.encode("utf-8"), secret.encode("utf-8"))
    except UnicodeEncodeError:
        tok_ok = False
    if not secret or not tok_ok:
        log_with_kv(log_metrics, logging.WARNING, "metrics auth failed")
        return _bare(401, "metrics auth failed — secret missing or wrong")
    # Render the LAST sampled snapshot only: no SQLite opens here, no sweep
    # (that moved to the sampler's cadence). The plan's rule is that a scrape
    # is a memory read of immutable data (4.1) — a DB outage must not fail it,
    # and must not be papered over by it either.
    _ensure_sampler()
    t0 = time.monotonic()
    body = metrics.render()
    _LAST_SCRAPE["size"] = float(len(body))
    metrics.observe("onesrm_scrape_duration_seconds", time.monotonic() - t0)
    return body, 200, {"Content-Type": "text/plain; version=0.0.4"}


# ── metric callbacks (moved from the push area: they measure the PROCESS
# and the DB, not push) ──────────────


_PUSH_TICK_LAST_OK = {"ts": 0.0}


def _push_tick_last_ok_ts():
    return _PUSH_TICK_LAST_OK["ts"]


metrics.gauge("onesrm_push_tick_last_success_timestamp_seconds", _push_tick_last_ok_ts)


# ── push pipeline readiness / last-tick answers ───────────────────────────
# The dead-man gauge above only says "a tick completed". These split the rest
# of the questions an operator actually asks: did the scheduler CALL (auth
# included)? is the configured mode the one ops expects? can delivery happen
# at all? was anything due? what happened to it? Every series is derived from
# env or from the last COMPLETED tick — no netid, host, endpoint or content.
#
# producers: the route handler stamps the invocation; _run_tick writes the
# stats snapshot; push_send._record owns provider acceptance (send_total).
_PUSH_TICK_LAST_INVOCATION = {"ts": 0.0}
_PUSH_TICK_LAST = {"stats": {}}
_PUSH_TICK_STATES = ("due", "claimed", "sent", "failed", "dead", "held",
                     "audited", "skipped_deadline", "orphaned")


def _push_tick_last_invocation_ts():
    return _PUSH_TICK_LAST_INVOCATION["ts"]


def _push_conf_now():
    """The live push config, read at scrape time (late import avoids a cycle:
    routes_push imports this module at load)."""
    from .routes_push import _push_conf
    return _push_conf()


def _push_mode_now():
    c = _push_conf_now()
    return "off" if not c["enabled"] else ("dry-run" if c["dry_run"] else "live")


def _push_tick_items():
    st = _PUSH_TICK_LAST["stats"]
    if not st:
        return None      # no completed tick yet: no series, not a row of zeros
    return [((("state", k),), st.get(k, 0)) for k in _PUSH_TICK_STATES]


def _push_mode_series():
    return [((("mode", _push_mode_now()),), 1)]


def _push_expected_series():
    from .routes_push import _expected_mode
    want = _expected_mode()
    return [((("mode", want),), 1)] if want else None


def _push_mode_mismatch_series():
    from .routes_push import _expected_mode
    want = _expected_mode()
    if not want:
        return None      # nobody declared an intent: no match/mismatch claim
    return [((), 0 if want == _push_mode_now() else 1)]


def _push_configured():
    return 1.0 if _push_conf_now()["configured"] else 0.0


def _push_ready():
    """Delivery is possible right now: live mode AND VAPID keys present."""
    c = _push_conf_now()
    return 1.0 if c["enabled"] and not c["dry_run"] and c["configured"] else 0.0


metrics.gauge("onesrm_push_tick_last_invocation_timestamp_seconds", _push_tick_last_invocation_ts)
metrics.gauge("onesrm_push_configured", _push_configured)
metrics.gauge("onesrm_push_ready", _push_ready)
metrics.gauge_family("onesrm_push_mode", _push_mode_series)
metrics.gauge_family("onesrm_push_expected_mode", _push_expected_series)
metrics.gauge_family("onesrm_push_mode_mismatch", _push_mode_mismatch_series)
metrics.gauge_family("onesrm_push_tick_items", _push_tick_items)


# ── DB collector: ONE sampled snapshot, rendered read-only ────────────────
# GET /internal/metrics must not touch SQLite (plan 4.1): a scrape reads the
# last snapshot this sampler produced. One short-lived connection per sample
# with a 2s busy wait, so a busy writer delays ONE sample instead of a scrape.
# `ok` and `last_success` are exported separately, and a failed sample renders
# the DB series as ABSENT — never as 0, which reads like a measured zero. That
# zero is exactly how a missing DB used to look healthy (`db_size_bytes 0.0`
# and /healthz 200, because the gauge's connect() recreated an empty file).
COLLECTOR_INTERVAL_S = 20.0
COLLECTOR_TIMEOUT_S = 2
COLLECTOR = "db"

_state_lock = threading.Lock()
_state = {"ok": None, "last_success": 0.0,
          "values": None, "family": None, "hist": None}
_sampler_started = False
_LAST_SCRAPE = {"size": 0.0}


def _sample_db():
    """Every DB-derived value over ONE read-only connection. Raises when the DB
    is unreadable."""
    # connect() is for writers: it CREATES a missing file (which hides the
    # outage this exporter exists to report) and sets journal_mode on every
    # open. A sampler must do neither, so it opens read-only — that is what
    # makes the vanished-before-open race safe, with no isfile() pre-check
    # (checking then opening was itself the race).
    with dbmod.suppress_query_metrics():
        c = dbmod.connect_ro(timeout=COLLECTOR_TIMEOUT_S)
        try:
            values = {name: float(fn(c)) for name, fn in _DB_GAUGES}
            family = _activity_by_hour(c)
            hist = _user_db_bytes_counts(c)
        finally:
            c.close()
    return {"values": values, "family": family, "hist": hist}


def sample_now():
    """Refresh the snapshot synchronously; returns a copy of it (test hook)."""
    try:
        snap = _sample_db()
    except Exception:
        with _state_lock:
            _state.update(ok=False, values=None, family=None, hist=None)
            return dict(_state)
    with _state_lock:
        _state.update(ok=True, last_success=time.time(), **snap)
        return dict(_state)


def _sampler_loop():
    # Wait one interval FIRST: the first scrape after a boot renders no DB
    # series at all (quiet boot — no false page), then data lands within 20s.
    while True:
        time.sleep(COLLECTOR_INTERVAL_S)
        try:
            sweep_idle_visits()    # 30-min idle threshold, sampled every 20s
        except Exception:
            pass
        sample_now()


def _ensure_sampler():
    """Start the daemon sampler on first use; importing opens no connection."""
    global _sampler_started
    with _state_lock:
        if _sampler_started:
            return
        _sampler_started = True
    threading.Thread(target=_sampler_loop, name="onesrm-db-collector",
                     daemon=True).start()


def _snap_value(name):
    with _state_lock:
        values = _state["values"]
    return None if values is None else values.get(name)


def _snap_family():
    with _state_lock:
        return _state["family"]


def _snap_hist():
    with _state_lock:
        return _state["hist"]


def _collector_ok():
    with _state_lock:
        ok = _state["ok"]
    return None if ok is None else [((("collector", COLLECTOR),), 1.0 if ok else 0.0)]


def _collector_last_success():
    with _state_lock:
        ts = _state["last_success"]
    return [((("collector", COLLECTOR),), ts)] if ts > 0 else None


metrics.gauge_family("onesrm_collector_ok", _collector_ok)
metrics.gauge_family("onesrm_collector_last_success_timestamp_seconds",
                     _collector_last_success)
metrics.gauge("onesrm_scrape_size_bytes", lambda: _LAST_SCRAPE["size"])


# ── Process and storage gauges ────────────────────────────────────────────
# Everything here is a RENDER-TIME callback (metrics.gauge runs it once per
# scrape, ~1/30s), so it must stay cheap and never raise. The whole block
# answers "is this process healthy and is the data growing" — the questions
# the existing sync/push counters cannot see at all. The DB-derived series
# below are registered at the bottom of this file against the sampler's
# snapshot, not against a live connection.

def _proc_rss_bytes():
    """Resident set size from /proc/self/statm (pages * page_size).
    Linux-only by design: prod is a Linux container. On any other platform
    or a missing file the gauge renders 0 rather than raising."""
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return 0.0


def _proc_threads():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("Threads:"):
                    return float(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0.0


def _db_stat(fn):
    """Run one read-only DB probe for a gauge; 0 on any failure.

    Deliberately NOT using db() — a gauge must never open a request-scoped
    connection or join an in-flight transaction (it would render mid-commit
    state and could deadlock a scrape against a busy writer). A private
    short-lived connection reads the same WAL snapshot safely.
    """
    try:
        c = dbmod.connect()
        try:
            return float(fn(c))
        finally:
            c.close()
    except Exception:
        return 0.0


def _activity_by_hour(c):
    """People active in each hour of the day, over the last 7 days, in IST.

    The live counter cannot answer this: it resets on deploy and Prometheus
    keeps every uid series it has ever seen, so counting series reports the
    all-time user count forever (measured: panel said 11 while 3 people were
    actually active). usage_events is the only honest source.

    Buckets are hour-of-day, not wall-clock, because the question is "when do
    people use it", not "was the site busy at 3pm last Tuesday". A fixed +19800
    offset is correct here: India has one timezone and no DST, so naming
    'Asia/Kolkata' in SQL would buy nothing.

    Empty hours are absent rather than zero — a scrape with no window data
    returns nothing, and a quiet 04:00 simply has no row.
    """
    rows = c.execute(
        "SELECT CAST(strftime('%H', ts + 19800, 'unixepoch') AS INTEGER) AS h,"
        " COUNT(DISTINCT user)"
        " FROM usage_events"
        f" WHERE user != '' AND ts >= {_now_sql()} - 7*86400"
        f" AND ts <= {_now_sql()}"
        " GROUP BY h").fetchall()
    return [((("hour", f"{h:02d}"),), n) for h, n in rows]


def _db_size_bytes(c):
    return c.execute("SELECT page_count * page_size FROM pragma_page_count(), "
                     "pragma_page_size()").fetchone()[0]


def _db_wal_bytes(c):
    """WAL file size on disk.

    PRAGMA wal_checkpoint returns (busy, log, checkpointed) where busy=-1
    means "another connection held it" — NOT a size. An earlier version
    multiplied that -1 by the page size and published a negative byte count.
    Read the file instead: it exists exactly when SQLite has a WAL.
    """
    try:
        return float(os.path.getsize(str(_db_path()) + "-wal"))
    except OSError:
        return 0.0


def _count(table):
    """Row count for one of the FIXED tables below (never user input)."""
    return lambda c: c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


metrics.gauge("onesrm_process_rss_bytes", _proc_rss_bytes)
metrics.gauge("onesrm_process_threads", _proc_threads)
# Table sizes worth watching, registered explicitly rather than in a loop so
# each series name is greppable as a literal in this file (the observability
# asset guard asserts every series an asset references exists in app/).


# ── Product analytics, derived from data SQLite already holds ─────────────
# Every gauge below reads a table the app has been writing since early
# migrations (users, cookies, usage_events). Each one is a RENDER-TIME query
# against a private short-lived connection (_db_stat), so a scrape costs one
# small SELECT and NEVER adds a write on a student's request path.
#
# Why gauges instead of counters: a counter accumulates from process start,
# so a restart silently resets "how many users exist" to zero and the panel
# lies for the rest of the day. These are properties of the DATABASE, not of
# this process, so they are read fresh on every scrape.
#
# All of them are plain numbers with NO per-user label, so none of them can
# leak a netid into a LAN-served dashboard (see the `uid` rule in
# app/metrics.py). Per-user breakdowns that Grafana cannot hold here without
# exploding cardinality are served as a distribution instead — see
# onesrm_user_db_bytes_bucket below.


def _distinct_users(c):
    return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def _now_sql():
    """The clock the usage queries compare against — SQLite's, in prod.

    Rows are stamped with the DB's clock, so the window must be measured with
    the SAME clock or the two drift apart under load and a user who is 1 day
    back flips across the 24h line mid-suite. Tests that seed their own
    timeline pass their own timestamp here instead of racing wall-clock.
    """
    return "strftime('%s','now')"


def _active_users_24h(c, now_sql=None):
    """Distinct people who did ANYTHING in the last 24h.

    The live counter onesrm_active_users_total{uid} answers "who is on right
    now" but resets on every deploy and double-counts an event per user, so it
    cannot answer "how many people used the app today". This reads usage_events
    directly: one row per event, one user column, a 24h floor on ts.
    """
    now_sql = now_sql or _now_sql()
    return c.execute("SELECT COUNT(DISTINCT user) FROM usage_events "
                     f"WHERE ts >= {now_sql} - 86400 "
                     "AND user != ''").fetchone()[0]


def _active_users_7d(c, now_sql=None):
    now_sql = now_sql or _now_sql()
    return c.execute("SELECT COUNT(DISTINCT user) FROM usage_events "
                     f"WHERE ts >= {now_sql} - 7*86400 "
                     "AND user != ''").fetchone()[0]


def _new_users_24h(c, now_sql=None):
    """First-time users: accounts whose EARLIEST usage event is within 24h.

    This is "first time login" in the sense the dashboard needs — the moment
    they first did anything. A user row created but never used does not count,
    and an existing account that finally opened the app DOES, which is what
    "new users came" means when reading a growth curve.
    """
    now_sql = now_sql or _now_sql()
    return c.execute(
        "SELECT COUNT(*) FROM (SELECT user, MIN(ts) AS first_ts FROM usage_events "
        f"WHERE user != '' GROUP BY user HAVING first_ts >= {now_sql} - 86400)"
    ).fetchone()[0]


def _new_users_7d(c, now_sql=None):
    now_sql = now_sql or _now_sql()
    return c.execute(
        "SELECT COUNT(*) FROM (SELECT user, MIN(ts) AS first_ts FROM usage_events "
        f"WHERE user != '' GROUP BY user HAVING first_ts >= {now_sql} - 7*86400)"
    ).fetchone()[0]


def _returning_users_24h(c, now_sql=None):
    """Active in the last 24h, but NOT first-timers: the loyalty number."""
    now_sql = now_sql or _now_sql()
    return c.execute(
        "SELECT COUNT(*) FROM (SELECT user, MIN(ts) AS first_ts FROM usage_events "
        f"WHERE user != '' GROUP BY user HAVING MAX(ts) >= {now_sql} - 86400 "
        f"AND first_ts < {now_sql} - 86400)"
    ).fetchone()[0]


def _sessions_open(c):
    """Live login sessions in the cookies table (read-time expiry, so a row
    older than SESSION_MAX_AGE is already dead even if it is still present)."""
    return c.execute("SELECT COUNT(*) FROM cookies WHERE created > strftime('%s','now') - 2592000").fetchone()[0]


def _users_with_data(c):
    """Accounts that have actually synced at least once (last_fetch set)."""
    return c.execute("SELECT COUNT(*) FROM users WHERE last_fetch > 0").fetchone()[0]


def _last_sync_age_seconds(c):
    """Seconds since ANY user last completed a sync. The stale-data alarm:
    if this climbs past a day the whole product is frozen even though the
    process looks healthy."""
    row = c.execute("SELECT MAX(last_fetch) FROM users").fetchone()
    ts = int(row[0] or 0) if row else 0
    if ts <= 0:
        return 0.0
    return float(max(0, time.time() - ts))


def _last_usage_event_age(c):
    """Seconds since the newest usage_events row. Proves telemetry is alive:
    a meter that stops moving is the difference between 'quiet' and 'broken'."""
    row = c.execute("SELECT MAX(ts) FROM usage_events").fetchone()
    ts = int(row[0] or 0) if row else 0
    if ts <= 0:
        return 0.0
    return float(max(0, time.time() - ts))


# Per-user storage is bucketed, never labelled per user: a per-account size in
# a public, LAN-served dashboard is the same PII leak as a netid label. The
# buckets answer "how big is a typical user" and "is anyone an outlier".
# Range 16KB..4MB — a synced student sits around 100-600KB (attendance + marks
# + subjects + timetable + SCOPE blobs together).
_DB_SIZE_BUCKETS = (16384, 32768, 65536, 131072, 262144, 524288,
                    1048576, 2097152, 4194304)


def _user_row_bytes_sql():
    """Bytes a single user occupies: the sum of the JSON blobs on their row.
    Every column is COALESCEd because a never-synced account has NULLs, and
    NULL + anything is NULL, which would silently drop that user from every
    bucket instead of counting them at the bottom."""
    return ("SELECT COALESCE(length(attendance_json),0) + "
            "COALESCE(length(marks_json),0) + "
            "COALESCE(length(subjects_json),0) + "
            "COALESCE(length(scope_json),0) + "
            "COALESCE(length(personal_details_json),0) + "
            "COALESCE(length(exam_schedule_json),0) + "
            "COALESCE(length(faculty_map_json),0) + "
            "COALESCE(length(photo_b64),0) FROM users")


def _user_db_bytes_counts(c):
    """Cumulative counts at-or-below each _DB_SIZE_BUCKETS boundary."""
    rows = [int(r[0] or 0) for r in c.execute(_user_row_bytes_sql())]
    return [sum(1 for v in rows if v <= le) for le in _DB_SIZE_BUCKETS]


def _user_db_bytes_buckets():
    """Cumulative count of users at-or-below each size bucket, or None.

    One full scan of `users` (one row per student) is cheaper than any index
    would be at this size, and it never touches the request path. Kept
    connection-owning for direct callers; the sampler passes its connection
    to _user_db_bytes_counts instead.
    """
    try:
        c = dbmod.connect()
        try:
            return _user_db_bytes_counts(c)
        finally:
            c.close()
    except Exception:
        return None





# ── Visit span: how long one sitting actually lasts ───────────────────────
# Lives here, not in app.py, because app.py is line-ratcheted (see
# scripts/check_architecture.py) and this is self-contained telemetry.
# usage_events already stores one row per page view / tab view, so per-VIEW
# duration is derivable later; what it cannot say is "how long was someone
# here". A visit is a run of activity with no gap longer than SESSION_GAP_S.
# Tracking it in memory is enough: the span is only recorded when a visit
# ENDS (a gap is observed), so nothing is lost on restart except the visit in
# flight, which the restart would have truncated anyway.
SESSION_GAP_S = 1800          # 30 min idle ends a visit
VISIT_MAP_CAP = 4096          # bound on the per-netid maps, same idea as VISIT_MAP_CAP
_visit_start = {}             # netid -> monotonic ts of the first activity
_visit_last = {}              # netid -> monotonic ts of the latest activity

# usage_events already stores one row per page view / tab view, so per-VIEW
# duration is derivable later; what it cannot say is "how long was someone
# here". A visit is a run of activity with no gap longer than SESSION_GAP_S.
# Tracking it in memory is enough: the span is only recorded when a visit
# ENDS (a gap is observed), so nothing is lost on restart except the visit in
# flight, which would have been truncated by the restart anyway.


def track_session_activity(netid, now=None):
    """Fold one activity tick into the caller's current visit.

    Says nothing to Prometheus until the visit closes; closing emits the span
    into onesrm_user_session_span_seconds. Cheap: two dict reads/writes.
    """
    try:
        now = time.monotonic() if now is None else now
        last = _visit_last.get(netid)
        if last is None or now - last > SESSION_GAP_S:
            # a previous visit ended exactly here — record its span first
            if last is not None:
                start = _visit_start.get(netid, last)
                _emit_session_span(last - start)
            _visit_start[netid] = now
        # bound the maps like every other per-user limiter in this module
        if len(_visit_last) > VISIT_MAP_CAP:
            _visit_start.clear()
            _visit_last.clear()
            _visit_start[netid] = now
        _visit_last[netid] = now
    except Exception:
        pass


def _emit_session_span(seconds):
    try:
        metrics.observe("onesrm_user_session_span_seconds", max(0.0, seconds))
    except Exception:
        pass


def sweep_idle_visits(now=None):
    """Close visits that have gone quiet but never produced a new tick.

    Without this, the LAST visit of every sitting is never recorded — someone
    opens the app, reads for 4 minutes, and leaves, and nothing fires because
    a gap is only noticed on the NEXT visit. Called from the metrics render
    path (once per scrape), which is cheap and needs no scheduler.
    """
    try:
        now = time.monotonic() if now is None else now
        for netid in list(_visit_last.keys()):
            last = _visit_last[netid]
            if now - last > SESSION_GAP_S:
                start = _visit_start.get(netid, last)
                _emit_session_span(last - start)
                _visit_start.pop(netid, None)
                _visit_last.pop(netid, None)
    except Exception:
        pass

# ── Per-user storage histogram ────────────────────────────────────────────
# Rendered as a proper Prometheus histogram: the bucket boundaries are fixed
# at import, the cumulative counts come from the sampler's snapshot.
metrics.histogram_provider("onesrm_user_db_bytes", _snap_hist, _DB_SIZE_BUCKETS)


# ── DB-derived series: registered against the sampler's snapshot ─────────
# Table sizes worth watching, registered explicitly rather than in a loop so
# each series name is greppable as a literal in this file (the observability
# asset guard asserts every series an asset references exists in app/):
#   users              — growth = real adoption
#   push_subscriptions — growth without users = dead devices accumulating
#   push_sent_log      — retention-managed (30d); growth means pruning broke
#   usage_events       — retention-managed (365d); same signal
# Each callback returns None when the last sample failed, so the series is
# absent rather than a zero the dashboard would read as measured data.
_DB_GAUGES = (
    ("onesrm_db_size_bytes", _db_size_bytes),
    ("onesrm_db_wal_bytes", _db_wal_bytes),
    ("onesrm_rows_users", _count("users")),
    ("onesrm_rows_push_subscriptions", _count("push_subscriptions")),
    ("onesrm_rows_push_sent_log", _count("push_sent_log")),
    ("onesrm_rows_usage_events", _count("usage_events")),
    ("onesrm_users_total", _distinct_users),
    ("onesrm_users_synced_total", _users_with_data),
    ("onesrm_auth_sessions_active", _sessions_open),
    ("onesrm_users_active_24h", _active_users_24h),
    ("onesrm_users_active_7d", _active_users_7d),
    ("onesrm_users_new_24h", _new_users_24h),
    ("onesrm_users_new_7d", _new_users_7d),
    ("onesrm_users_returning_24h", _returning_users_24h),
    ("onesrm_last_sync_age_seconds", _last_sync_age_seconds),
    ("onesrm_last_usage_event_age_seconds", _last_usage_event_age),
    # The shared faculty mirror is the one dataset that is NOT per-student, so
    # its coverage answers a question no user table can: how much of the
    # directory has a detail page behind it. No name, slug or phone leaves the
    # DB — one ratio.
    ("onesrm_faculty_detail_coverage_ratio", faculty_store.coverage),
)
for _name, _fn in _DB_GAUGES:
    metrics.gauge(_name, lambda _n=_name: _snap_value(_n))
# Labelled family: one series per hour of the day ("00".."23"). Replaces the
# counter-based "when are people using it" panel, which could only ever return
# the all-time uid-series count. See _activity_by_hour.
metrics.gauge_family("onesrm_activity_by_hour", _snap_family)


# ── Browser health samples ───────────────────────────────────────────
# THE QUESTION this stream answers, and the only one: is a real student's
# browser failing to BOOT this bundle, or failing to take a service-worker
# update? CI runs one Chromium against a seeded server, so it can never observe
# an engine that cannot parse the shipped bundle, a hydration that throws on
# real data, or a worker update that fails on a real device.
#
# THE MEASUREMENT POINT is the boot outcome boundary in web/src/main.ts: the
# page-load IIFE reports once, after `hydrateAll` either resolved or threw. That
# is the earliest moment the answer is known and the latest moment the page is
# still alive to say it.
#
# SILENCE IS NOT HEALTH, and this is the caveat an operator reads first. A
# bundle that never executes, a first load that dies before the script runs, and
# an offline device all emit NOTHING. They are unknown, never "ok". So read the
# stream as a RATIO OF SAMPLES, and check a collapse in sample volume before
# reading any outcome value.
#
# No identifier of any kind: no netid, no IP, no cookie, no fingerprint, no raw
# URL, no stack text, no portal content. The payload is two closed-vocabulary
# slugs, and the rate limit is GLOBAL because a per-user bucket would need the
# very identifier this contract bans.
#
# Deliberately written nowhere but Prometheus: no `usage_events` row and no
# `_track()` call, so a health sample can never inflate a product count. Bounded
# by payload shape, one global rate window, and the scrape's own retention.
_HEALTH_OUTCOMES = frozenset({"ok", "boot-failed", "sw-update-failed", "offline"})
# Two slugs, nothing else. App-wide MAX_CONTENT_LENGTH (16 KiB) already caps the
# body; this is the shape assertion on top of it.
_MAX_HEALTH_BODY = 256
_HEALTH_WINDOW_S = 1.0
_HEALTH_PER_WINDOW = 20      # samples per second across ALL users — global
_health_window = [0.0, 0]    # [window_start, count], one global bucket


def _health_enabled():
    """BROWSER_HEALTH_SAMPLES, read per call so ops flips it without a reboot.

    Not an AppConfig boot knob on purpose: config.py keeps request-time switches
    env-per-call, so enabling collection never needs a restart.
    """
    return _flag(os.environ.get("BROWSER_HEALTH_SAMPLES"), False)


def _health_rate_ok():
    """One global window, under the shared rate lock.

    No key, because there is no identity to key on. AGENTS.md puts every rate
    limit in app/state.py behind ONE lock; `_rate_lock` is that lock, exported
    for exactly this cross-structure case, so this adds no second structure.
    """
    now = time.monotonic()
    with _rate_lock:
        if now - _health_window[0] >= _HEALTH_WINDOW_S:
            _health_window[0], _health_window[1] = now, 0
        if _health_window[1] >= _HEALTH_PER_WINDOW:
            return False
        _health_window[1] += 1
        return True


def track_health():
    """POST /api/health/sample  {"route": "<tab>", "outcome": "<slug>"} -> 204 always.

    The third closed piece is the ROUTE vocabulary: `route` is the server's own
    `active_tab`, echoed back from <body data-health-route>, so the browser can
    never name a route the server did not render.
    """
    try:
        if not _health_enabled():
            return "", 204      # shipped OFF: no metric, and no drop to count
        # Call-time import: app.app imports THIS module for healthz and
        # internal_metrics, so a module-level import would be a cycle. Same
        # deferred back-edge as _db_path() above.
        from .app import _TAB_NAMES, get_current_user
        if not get_current_user():
            return "", 204      # same access control as /api/track/tab
        if (request.content_length or 0) > _MAX_HEALTH_BODY:
            metrics.inc("onesrm_browser_health_dropped_total", reason="size")
            return "", 204
        if not _health_rate_ok():
            metrics.inc("onesrm_browser_health_dropped_total", reason="rate")
            return "", 204
        d = request.get_json(silent=True)
        route = d.get("route") if isinstance(d, dict) else None
        outcome = d.get("outcome") if isinstance(d, dict) else None
        # Both vocabularies are module-level frozensets, so a client cannot mint
        # a label value and blow up Prometheus cardinality.
        if not (isinstance(outcome, str) and outcome in _HEALTH_OUTCOMES):
            metrics.inc("onesrm_browser_health_dropped_total", reason="outcome")
            return "", 204
        if not (isinstance(route, str) and route in _TAB_NAMES):
            metrics.inc("onesrm_browser_health_dropped_total", reason="route")
            return "", 204
        metrics.inc("onesrm_browser_health_total", route=route, outcome=outcome)
    except Exception:
        pass   # telemetry must never break the UI
    return "", 204
