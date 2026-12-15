"""Exporter contract: cached scrape, zero DB opens, honest failure (plan 4.1).

GET /internal/metrics must render the last sampled snapshot only. A scrape
opens no SQLite connection and records no statement, a DB outage leaves it at
HTTP 200 with `onesrm_collector_ok 0` and the DB series ABSENT (never a zero
that reads as measured data), and the collector itself never recreates a
missing DB file (sqlite3.connect() would, which used to make /healthz answer
200 again) or rewrites its journal mode — it samples through its own
read-only open (db.connect_ro), not the application writer's connect().

Offline: temp DATA_DIR, no server, no network. Runner style: check(name, fn)
+ dynamic TOTAL, copied from test_metrics.py.
"""
import atexit
import os
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

TMP = tempfile.mkdtemp(prefix="osrm-exporter-")
os.environ["DATA_DIR"] = TMP
os.environ.setdefault("SYNC_QUEUE_WAIT_S", "0")
os.environ["METRICS_SECRET"] = "exporter-token"
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

from app import app as A  # noqa: E402
from app import db as D  # noqa: E402
from app import metrics as M  # noqa: E402
from app import observability as O  # noqa: E402

# The sampler sleeps one interval BEFORE its first sample; keep it asleep for
# the whole suite so every check owns the snapshot state it asserts on.
O.COLLECTOR_INTERVAL_S = 3600.0

cl = A.app.test_client()
HDR = {"X-Metrics-Token": "exporter-token"}

FAILS = []
TOTAL = [0]


def check(name, fn):
    TOTAL[0] += 1
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")
    except Exception as e:
        FAILS.append(name)
        print(f"FAIL  {name}: raised {type(e).__name__}: {e}")


def scrape():
    r = cl.get("/internal/metrics", headers=HDR)
    return r.status_code, r.data.decode()


# ── quiet boot: no sample yet = no collector health, no DB values ─────────
def t_quiet_boot():
    code, body = scrape()
    assert code == 200, f"scrape must answer 200, got {code}"
    assert "onesrm_collector_ok" not in body, \
        "before the first sample neither collector series may render"
    assert "onesrm_collector_last_success" not in body, body[:300]
    assert "onesrm_db_size_bytes" not in body, \
        "before the first sample no DB-derived value may render (no false page on boot)"
    assert "onesrm_process_rss_bytes" in body, \
        "process gauges are live and must still render"


def t_help_for_every_series():
    _, body = scrape()
    names = set(re.findall(r"^# TYPE (\S+) ", body, re.M))
    assert names, "no TYPE lines at all"
    missing = sorted(n for n in names if f"# HELP {n} " not in body)
    assert not missing, f"series rendered without HELP: {missing}"


# ── zero DB opens / zero statements per scrape ───────────────────────────
def t_zero_db_opens_per_scrape():
    O.sample_now()                       # warm snapshot: the scrape has values
    stats = {"opens": 0, "stmts": 0}
    orig_connect, orig_record = D.connect, D._record_query

    def count_connect(*a, **k):
        stats["opens"] += 1
        return orig_connect(*a, **k)

    def count_record(sql, dur):
        stats["stmts"] += 1
        return orig_record(sql, dur)

    D.connect, D._record_query = count_connect, count_record
    try:
        for i in (1, 2):
            before = dict(stats)
            code, body = scrape()
            after = dict(stats)
            assert code == 200, code
            assert after["opens"] - before["opens"] == 0, \
                f"scrape {i} opened the DB {after['opens'] - before['opens']} times"
            assert after["stmts"] - before["stmts"] == 0, \
                f"scrape {i} recorded {after['stmts'] - before['stmts']} statements"
            assert "onesrm_db_size_bytes " in body, \
                f"scrape {i} must still render the warm snapshot's DB series"
    finally:
        D.connect, D._record_query = orig_connect, orig_record


def t_collector_queries_are_untimed():
    M.reset()
    snap = O.sample_now()
    assert snap["ok"] is True, snap
    for verb in ("SELECT", "PRAGMA"):
        assert M.hist_count("onesrm_db_query_duration_seconds", verb=verb) == 0, \
            f"collector {verb} statements entered the application SQL histogram"
        assert M.get("onesrm_db_queries_total", verb=verb) == 0, \
            f"collector {verb} statements entered onesrm_db_queries_total"


# ── a scrape has no side effects ─────────────────────────────────────────
def t_scrape_has_no_side_effects():
    """A scrape is a memory read of the last snapshot: it must open no SQLite
    connection at all. The sampler owns every DB touch; a scrape that opened one
    would join an in-flight transaction and could block a writer."""
    boom = []

    def refuse(*a, **k):
        boom.append(1)
        raise AssertionError("a scrape opened the database")

    saved = (O.dbmod.connect, O.dbmod.connect_ro)
    O.dbmod.connect = O.dbmod.connect_ro = refuse
    try:
        code, _ = scrape()
    finally:
        O.dbmod.connect, O.dbmod.connect_ro = saved
    assert code == 200, code
    assert not boom, "a scrape opened a DB connection — that is the sampler's cadence"


# ── honest failure, then recovery ────────────────────────────────────────
def t_honest_failure():
    dbpath = A.DB_PATH
    moved = dbpath + ".moved"
    os.rename(dbpath, moved)
    try:
        frozen = O.sample_now()          # this sample fails; ts stays at last good
        assert frozen["ok"] is False, frozen
        code, body = scrape()
        assert code == 200, f"a DB outage must not fail the scrape, got {code}"
        assert 'onesrm_collector_ok{collector="db"} 0' in body, body[:400]
        assert "onesrm_db_size_bytes " not in body, \
            "a failed sample must render the DB series as ABSENT, never as 0"
        ts_lines = [ln for ln in body.splitlines()
                    if ln.startswith("onesrm_collector_last_success_timestamp_seconds{")]
        assert ts_lines, "last_success must keep rendering the last good stamp"
        assert float(ts_lines[0].rsplit(" ", 1)[1]) == frozen["last_success"], \
            "last_success advanced on a failed sample"
        assert not os.path.exists(dbpath), \
            "the collector/scrape recreated the missing DB file (sqlite3.connect does)"
    finally:
        os.rename(moved, dbpath)


def t_recovery():
    before = O.sample_now()["last_success"]
    time.sleep(0.01)
    snap = O.sample_now()
    assert snap["ok"] is True, snap
    assert snap["last_success"] > before, "a good sample must advance last_success"
    code, body = scrape()
    assert code == 200, code
    assert 'onesrm_collector_ok{collector="db"} 1' in body, body[:400]
    size = [ln for ln in body.splitlines() if ln.startswith("onesrm_db_size_bytes ")]
    assert size, "recovered scrape must render onesrm_db_size_bytes"
    assert float(size[0].rsplit(" ", 1)[1]) > 0, f"db_size must be non-zero: {size[0]}"


# ── the sampler's OWN read-only open ─────────────────────────────────────
# The sampler used to reach the DB through db.connect(), which creates a
# missing file and sets journal_mode on every open. These pin the replacement:
# a genuine read-only open, no isfile()-then-open race, no immutable=1.

def _probe_fixture(name, mode=None):
    """A committed DB with a marker table at TMP/name, in `mode`. Returns
    (path, OPEN writer) so a live-WAL check really has a live writer."""
    p = os.path.join(TMP, name)
    w = sqlite3.connect(p, isolation_level=None)
    if mode:
        got = w.execute(f"PRAGMA journal_mode={mode}").fetchone()[0]
        assert got == mode, f"fixture could not enter {mode} mode (got {got})"
    w.execute("CREATE TABLE probe (n INTEGER)")
    w.execute("INSERT INTO probe VALUES (1)")
    return p, w


def t_ro_open_never_creates_the_file():
    p = os.path.join(TMP, "absent.db")
    try:
        D.connect_ro(p)
    except sqlite3.OperationalError:
        pass
    else:
        raise AssertionError("connect_ro() opened a nonexistent file")
    assert not os.path.exists(p), "connect_ro() created the DB file"


def t_ro_open_reads_live_wal_not_immutable():
    p, w = _probe_fixture("live-wal.db", "wal")
    c = D.connect_ro(p)
    try:
        assert [r["n"] for r in c.execute("SELECT n FROM probe")] == [1]
        assert isinstance(c.execute("SELECT n FROM probe").fetchone(), sqlite3.Row), \
            "read-only open lost the sqlite3.Row row contract"
        w.execute("INSERT INTO probe VALUES (2)")     # committed AFTER the open
        w.execute("BEGIN")
        w.execute("INSERT INTO probe VALUES (99)")    # in flight, never committed
        rows = [r["n"] for r in c.execute("SELECT n FROM probe")]
        w.execute("ROLLBACK")
    finally:
        c.close()
        w.close()
    assert rows == [1, 2], \
        f"read-only open must see committed WAL rows only (immutable=1 hides them): {rows}"


def t_ro_open_keeps_every_supported_journal_mode():
    # SQLite persists only "rollback vs wal" in the header: delete, truncate and
    # persist all report as `delete` on a NEW connection (they differ in how the
    # journal FILE is handled, which is per-connection state). So the mode that
    # a sampler can actually corrupt is wal, and that is the one asserted.
    for mode in ("delete", "truncate", "persist", "wal"):
        p, w = _probe_fixture(f"mode-{mode}.db", mode)
        try:
            c = D.connect_ro(p)
            try:
                assert [r["n"] for r in c.execute("SELECT n FROM probe")] == [1], mode
            finally:
                c.close()
        finally:
            w.close()
        assert not os.path.exists(p + "-wal"), \
            f"the read-only open converted the {mode} DB to WAL"
        fresh = sqlite3.connect(p)
        try:
            assert fresh.execute("PRAGMA journal_mode").fetchone()[0] == \
                ("wal" if mode == "wal" else "delete"), mode
        finally:
            fresh.close()


def t_sample_does_not_convert_a_live_wal_db():
    # Same fixture the sampler really reads (full schema), left in WAL mode:
    # db.connect() would run PRAGMA journal_mode=delete and take the live DB
    # back to a rollback journal.
    p = os.path.join(TMP, "sample-mode.db")
    shutil.copy2(A.DB_PATH, p)
    w = sqlite3.connect(p, isolation_level=None)
    assert w.execute("PRAGMA journal_mode=wal").fetchone()[0] == "wal"
    w.close()
    old = A.DB_PATH
    A.DB_PATH = p
    try:
        snap = O.sample_now()
    finally:
        A.DB_PATH = old
    fresh = sqlite3.connect(p)
    try:
        active = fresh.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        fresh.close()
    assert snap["ok"] is True, snap
    assert active == "wal", f"the sampler converted the live DB to {active!r} mode"


def t_busy_db_fails_the_sample_not_the_scrape():
    p = os.path.join(TMP, "busy.db")
    shutil.copy2(A.DB_PATH, p)
    w = sqlite3.connect(p, isolation_level=None)
    w.execute("PRAGMA journal_mode=delete")
    w.execute("BEGIN EXCLUSIVE")          # no reader gets in for the whole block
    old = A.DB_PATH
    A.DB_PATH = p
    t0 = time.monotonic()
    try:
        snap = O.sample_now()
    finally:
        A.DB_PATH = old
        w.execute("ROLLBACK")
        w.close()
    waited = time.monotonic() - t0
    assert snap["ok"] is False, "an exclusively locked DB must fail the sample"
    assert waited >= O.COLLECTOR_TIMEOUT_S * 0.9, \
        f"the sample gave up after {waited:.2f}s — the short busy wait is gone"
    code, body = scrape()
    assert code == 200, f"a busy DB must not fail the scrape, got {code}"
    assert 'onesrm_collector_ok{collector="db"} 0' in body, body[:400]
    assert "onesrm_db_size_bytes " not in body, \
        "a busy sample must drop the DB series, never publish a stale/zero one"


def t_vanished_db_between_select_and_open():
    dbpath = A.DB_PATH
    away = os.path.join(TMP, "race-moved.db")
    if os.path.exists(away):
        os.remove(away)
    good = O.sample_now()
    assert good["ok"] is True, good
    orig = sqlite3.connect

    def racing_connect(*a, **k):
        if os.path.exists(dbpath):
            os.rename(dbpath, away)     # the file vanishes between selection and open
        return orig(*a, **k)

    sqlite3.connect = racing_connect
    try:
        bad = O.sample_now()
        recreated = os.path.exists(dbpath)
    finally:
        sqlite3.connect = orig
        if os.path.exists(away) and not os.path.exists(dbpath):
            os.rename(away, dbpath)
    assert bad["ok"] is False, "a vanished DB must fail the sample"
    assert bad["last_success"] == good["last_success"], \
        "a failed sample moved (or cleared) the last-success stamp"
    assert not recreated, "the sampler RECREATED the DB file it could not open"
    code, body = scrape()
    assert code == 200, code
    assert 'onesrm_collector_ok{collector="db"} 0' in body, body[:400]
    assert "onesrm_db_size_bytes " not in body, "a failed sample kept publishing DB values"
    # recovered: the same snapshot contract, with an EXACT new stamp
    time.sleep(0.01)
    after = O.sample_now()
    assert after["ok"] is True, after
    assert after["last_success"] > bad["last_success"], "recovery must advance last_success"
    code, body = scrape()
    assert code == 200, code
    line = [ln for ln in body.splitlines()
            if ln.startswith("onesrm_collector_last_success_timestamp_seconds{")]
    assert line, "recovered scrape lost the last-success series"
    assert float(line[0].rsplit(" ", 1)[1]) == after["last_success"], line


def t_a_scrape_never_reaches_sqlite():
    O.sample_now()                        # warm snapshot: there is something to render
    orig = sqlite3.connect

    def no_sqlite(*a, **k):
        raise AssertionError("a scrape opened SQLite")

    sqlite3.connect = no_sqlite
    try:
        code, body = scrape()
    finally:
        sqlite3.connect = orig
    assert code == 200, code
    assert "onesrm_db_size_bytes " in body, \
        "a warm scrape must render its snapshot with SQLite stubbed out"


# ── concurrency: 4 producers + a render in flight stays coherent ────────
_LINE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*\{[^}]*\}|^[a-zA-Z_:][a-zA-Z0-9_:]*")


def t_concurrent_render_is_coherent():
    errs = []

    def worker():
        try:
            for _ in range(300):
                M.observe("onesrm_http_request_duration_seconds", 0.02,
                          route="/x", method="GET")
        except Exception as e:                      # pragma: no cover
            errs.append(e)

    ts = [threading.Thread(target=worker) for _ in range(4)]
    for t in ts:
        t.start()
    bodies = []
    for _ in range(30):
        code, body = scrape()
        assert code == 200, code
        bodies.append(body)
    for t in ts:
        t.join()
    assert not errs, f"producer raised while rendering: {errs}"

    # One body carries SEVERAL series of this histogram (earlier checks
    # recorded other label sets), so monotonicity is per label set, not per
    # line order.
    bucket = re.compile(
        r'^onesrm_http_request_duration_seconds_bucket\{([^}]*)\} (\S+)$')
    for body in bodies:
        last, seen = {}, 0
        for ln in body.splitlines():
            if not ln or ln.startswith("#"):
                continue
            assert _LINE.match(ln), f"unparseable exposition line: {ln!r}"
            float(ln.rsplit(" ", 1)[1])           # every value must parse
            m = bucket.match(ln)
            if not m:
                continue
            seen += 1
            labels = dict(kv.split("=", 1) for kv in m.group(1).split(","))
            labels.pop("le", None)
            key = tuple(sorted(labels.items()))
            val = float(m.group(2))
            assert val >= last.get(key, -1.0), \
                f"cumulative bucket went backwards for {key}: {ln!r}"
            last[key] = val
        assert seen, "the histogram the producers wrote never rendered"


def t_label_escaping():
    M.inc("onesrm_sync_total", pipeline='q"b\\s', result="ok", error="")
    _, body = scrape()
    assert r'pipeline="q\"b\\s"' in body, \
        [ln for ln in body.splitlines() if "onesrm_sync_total" in ln][:3]


# ── perf record: a warm scrape must stay sub-100ms ──────────────────────
def t_scrape_perf():
    O.sample_now()
    times = []
    for _ in range(20):
        t0 = time.perf_counter()
        code, _body = scrape()
        times.append((time.perf_counter() - t0) * 1000.0)
        assert code == 200, code
    times.sort()
    median = statistics.median(times)
    p95 = times[int(round(0.95 * (len(times) - 1)))]
    print(f"       scrape ms on a warm fixture: median={median:.2f} "
          f"p95={p95:.2f} max={times[-1]:.2f}")
    assert median < 100, f"median scrape must stay under 100ms, got {median:.1f}ms"


for name, fn in [
    ("quiet boot: no collector series, no DB values, process gauges render", t_quiet_boot),
    ("every rendered series carries HELP", t_help_for_every_series),
    ("two scrapes: 0 DB opens and 0 statements each", t_zero_db_opens_per_scrape),
    ("collector statements never enter the app SQL histogram", t_collector_queries_are_untimed),
    ("a scrape opens no database connection", t_scrape_has_no_side_effects),
    ("DB gone: 200, collector_ok 0, last_success frozen, no DB series, no file", t_honest_failure),
    ("recovery: collector_ok 1, db_size present and non-zero", t_recovery),
    ("ro open: a missing file is an error, never a created DB", t_ro_open_never_creates_the_file),
    ("ro open: committed live WAL rows visible, in-flight row invisible", t_ro_open_reads_live_wal_not_immutable),
    ("ro open: works in delete/truncate/persist/wal and keeps the mode", t_ro_open_keeps_every_supported_journal_mode),
    ("sampler: a good sample does not convert a live WAL DB", t_sample_does_not_convert_a_live_wal_db),
    ("busy DB: short wait, sample fails, scrape 200 with DB series absent", t_busy_db_fails_the_sample_not_the_scrape),
    ("DB vanishes between selection and open: no file recreated, stamp frozen", t_vanished_db_between_select_and_open),
    ("a scrape never reaches SQLite (sqlite3.connect stubbed to raise)", t_a_scrape_never_reaches_sqlite),
    ("4 producers + render: parses, buckets non-decreasing", t_concurrent_render_is_coherent),
    ("a label with a quote and a backslash round-trips escaped", t_label_escaping),
    ("perf: warm scrape median < 100ms (numbers printed)", t_scrape_perf),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  exporter contract suite")
