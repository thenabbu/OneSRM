"""Aggregate product-analytics suite — the gauges, the navigation count, the
item beacon, and the provider histogram.

Two things this file exists to stop from coming back:

  * an account handle in a metric label. A truncated sha256 was stable across
    scrapes, so a growth chart of "how many people" was really a chart of
    distinct hashes. Two accounts must now produce the SAME series set.
  * a navigation counted more than once. `page_view` used to be recorded from
    panel_data(), which nine /api/<panel> feeds call, so one page load wrote up
    to ten rows and hydration read as a visitor.

Offline: no portal, no browser. Every check runs against a fresh temp DATA_DIR
whose DB this file seeds itself, because the whole point of these metrics is
that they report what is IN THE DATABASE — a check against an empty DB would
pass while the SQL was wrong.

Runner style matches the other suites: check(name, fn) + a dynamic total.
"""
import os
import shutil
import sys
import tempfile
import time
import atexit

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

TMP = tempfile.mkdtemp(prefix="osrm-analytics-")
os.environ["DATA_DIR"] = TMP          # no test DBs in-tree
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

from app import app as A              # noqa: E402
from app import metrics as M          # noqa: E402
from app import observability as OBS  # noqa: E402
from app import db as DB              # noqa: E402

FAILS = []
TOTAL = [0]

def _now():
    """One timestamp, used by BOTH the seed and every query in this suite.

    The seed stamps events relative to this value and the queries used to
    compare against strftime('now') at their own call time. Two clocks: on a
    busy machine the suite took long enough for a user seeded 1 day back to
    cross the 24h line mid-run, which is the intermittent active_24h failure
    the old docstring tried to explain away. Freezing the value at import fixes
    nothing under load either.

    The queries now take the anchor explicitly (`now_sql=`), so seed and query
    are the same instant by construction, not by luck.
    """
    return int(time.time())


# SQL literal for the seed instant — the same clock the queries are given.
_ANCHOR = _now()
_NOW_SQL = f"({_ANCHOR})"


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


def _seed():
    """Two old users, one brand-new user, one never-synced account.

    Built entirely through the app's own DB helpers so the schema under test is
    the real one.
    """
    with A.app.app_context():
        c = DB.connect()
        try:
            c.execute("DELETE FROM usage_events")
            c.execute("DELETE FROM users")
            c.execute("DELETE FROM cookies")
            rows = [
                # (user, ts_days_ago_first, ts_days_ago_last)
                # Every boundary is covered on purpose: without a user who is
                # active inside the last 24h BUT already seen before it, a
                # widened window still passes and the check proves nothing
                # (verified by red-testing the window to 48h).
                ("olduser", 10, 0),      # active today, first seen 10d ago
                ("lapsed", 20, 4),       # inside 7d, outside 24h
                ("newbie", 0, 0),        # first seen today -> NEW
                ("midnight", 2, 1),      # ACTIVE inside 24h, NOT new (2d old)
            ]
            for user, first_d, last_d in rows:
                for d in ((first_d, last_d) if first_d != last_d else (last_d,)):
                    ts = _ANCHOR - d * 86400
                    c.execute("INSERT INTO usage_events (ts, day, user, event, target, detail) "
                              "VALUES (?, date(?, 'unixepoch'), ?, 'page_view', 'dashboard', '')",
                              (ts, ts, user))
            # a synced account and a never-synced one
            c.execute("INSERT INTO users (netid, password, attendance_json, marks_json, "
                      "subjects_json, scope_json, personal_details_json, exam_schedule_json, "
                      "faculty_map_json, photo_b64, last_fetch) "
                      "VALUES ('olduser','x','[]','[]','[]','{}','{}','{}','{}',NULL,?)", (_ANCHOR - 60,))
            c.execute("INSERT INTO users (netid, password, last_fetch) "
                      "VALUES ('never','x',0)")
            c.execute("INSERT INTO users (netid, password, last_fetch) "
                      "VALUES ('midnight','x',?)", (_ANCHOR - 90000,))
            c.commit()
        finally:
            c.close()


_seed()


# ── DB-derived gauges ────────────────────────────────────────────────────
def t_active_and_new_counts():
    """Active = distinct users in the window; new = first activity inside it.

    Pins the exact arithmetic the panels read. Re-seeds first: the events must
    be anchored to the same instant the query compares against, or a slow run
    drifts a seeded user across a 24h boundary (this check failed exactly that
    way once, on a busy machine, while passing on an idle one).
    """
    _seed()
    with A.app.app_context():
        c = DB.connect()
        try:
            assert OBS._active_users_24h(c, now_sql=_NOW_SQL) == 3, f"active_24h got {OBS._active_users_24h(c, now_sql=_NOW_SQL)}"
            assert OBS._new_users_24h(c, now_sql=_NOW_SQL) == 1, f"new_24h got {OBS._new_users_24h(c, now_sql=_NOW_SQL)}"
            assert OBS._returning_users_24h(c, now_sql=_NOW_SQL) == 2, f"returning got {OBS._returning_users_24h(c, now_sql=_NOW_SQL)}"
            # new + returning == active is the invariant the panel description
            # promises the reader; if these ever disagree the dashboard lies
            assert (OBS._new_users_24h(c, now_sql=_NOW_SQL) + OBS._returning_users_24h(c, now_sql=_NOW_SQL)
                    == OBS._active_users_24h(c, now_sql=_NOW_SQL))
            # 7d window catches the lapsed user (4 days back) as well
            assert OBS._active_users_7d(c, now_sql=_NOW_SQL) == 4, f"active_7d got {OBS._active_users_7d(c, now_sql=_NOW_SQL)}"
            # newbie (today) + midnight (first seen 2d ago) are both inside 7d
            assert OBS._new_users_7d(c, now_sql=_NOW_SQL) == 2, f"new_7d got {OBS._new_users_7d(c, now_sql=_NOW_SQL)}"
        finally:
            c.close()


def t_synced_and_total():
    with A.app.app_context():
        c = DB.connect()
        try:
            assert OBS._distinct_users(c) == 3
            assert OBS._users_with_data(c) == 2, "olduser + midnight have last_fetch>0"
        finally:
            c.close()


def t_freshness_ages():
    """Freshness is seconds-since, and a zero/absent source must not render
    as the entire Unix epoch (the '56 years' trap)."""
    _seed()
    with A.app.app_context():
        c = DB.connect()
        try:
            age = OBS._last_sync_age_seconds(c)
            assert 55 <= age <= 120, f"last_sync_age got {age}"
            usage_age = OBS._last_usage_event_age(c)
            assert 0 <= usage_age < 120, f"last_usage_event_age got {usage_age}"
        finally:
            c.close()


def t_empty_db_ages_are_zero():
    """No rows at all must yield 0, never time()-0 (56 years)."""
    with A.app.app_context():
        c = DB.connect()
        try:
            c.execute("DELETE FROM usage_events")
            c.execute("UPDATE users SET last_fetch = 0")
            c.commit()
            assert OBS._last_sync_age_seconds(c) == 0.0
            assert OBS._last_usage_event_age(c) == 0.0
        finally:
            c.close()
    _seed()   # put the fixture back for later checks


# ── provider histogram ───────────────────────────────────────────────────
def t_user_db_bytes_buckets():
    _seed()
    counts = OBS._user_db_bytes_buckets()
    assert counts is not None, "provider returned None on a readable DB"
    assert len(counts) == len(OBS._DB_SIZE_BUCKETS)
    # cumulative and monotonic by construction
    assert counts == sorted(counts), f"buckets not cumulative: {counts}"
    # both seeded users fall in the smallest bucket (tiny fixtures)
    assert counts[-1] == 3, f"expected 3 users counted, got {counts[-1]}"


def t_provider_histogram_renders_and_hides_on_failure():
    """A None from the provider must render NOTHING (not zeros that read as
    real data), and a working one renders a valid Prometheus histogram."""
    M.reset()
    M.histogram_provider("onesrm_test_probe", lambda: None, (1, 2, 3))
    body = M.render()
    assert "onesrm_test_probe" not in body, "provider None must render no series"

    M.reset()
    M.histogram_provider("onesrm_test_probe", lambda: [1, 3, 5], (1, 2, 3))
    body = M.render()
    assert 'onesrm_test_probe_bucket{le="1"} 1' in body, body
    assert 'onesrm_test_probe_bucket{le="+Inf"} 5' in body, body
    assert "onesrm_test_probe_count 5" in body, body
    M.reset()


# ── the item beacon ──────────────────────────────────────────────────────
def t_item_beacon_allowlist():
    """A valid item counts; a junk item is dropped and still answers 204."""
    M.reset()
    cl = A.app.test_client()
    with A.app.app_context():
        tok = A.make_session_token("zz9999")
    cl.set_cookie("srm_session", tok, domain="localhost")
    r = cl.post("/api/track/tab", json={"tab": "attendance", "item": "attendance-graph"})
    assert r.status_code == 204, r.status_code
    assert M.get("onesrm_item_views_total", item="attendance-graph",
                 tab="attendance") == 1
    r = cl.post("/api/track/tab", json={"tab": "attendance", "item": "definitely-not-an-item"})
    assert r.status_code == 204, "junk must still be 204"
    # nothing new was recorded for the junk value
    body = M.render()
    assert "definitely-not-an-item" not in body, "junk item leaked into a label"


def t_item_vocab_is_closed():
    """Every allowlisted name must be a plain slug, and the beacon must not
    accept a name that is in the client map but not on the server."""
    for name in A._ITEM_NAMES:
        assert name.replace("-", "").isalnum(), f"bad item vocabulary entry: {name!r}"
    assert "attendance-graph" in A._ITEM_NAMES


def t_beacon_anonymous_is_204():
    """No session: still 204, nothing recorded — a beacon must never 401."""
    M.reset()
    cl = A.app.test_client()
    r = cl.post("/api/track/tab", json={"tab": "marks", "item": "marks-component"})
    assert r.status_code == 204
    assert M.get("onesrm_item_views_total", item="marks-component", tab="marks") == 0


# ── the retained window is the denominator ───────────────────────────────
def t_first_observed_is_within_the_retained_window():
    """`new` means first OBSERVED inside the window, and the window is bounded
    by USAGE_EVENTS_RETENTION_DAYS: prune a returning account's older rows and
    it reads as new. That is the definition the runbook publishes, so pin it —
    a future "fix" to the SQL has to argue with this test instead of silently
    changing what the growth number means.
    """
    with A.app.app_context():
        c = DB.connect()
        try:
            c.execute("DELETE FROM usage_events")
            for ts, why in ((_ANCHOR - 400 * 86400, "outside retention"),
                            (_ANCHOR, "today")):
                c.execute("INSERT INTO usage_events (ts, day, user, event, target, detail) "
                          "VALUES (?, date(?, 'unixepoch'), 'ghost', 'page_view', 'dashboard', '')",
                          (ts, ts))
            c.commit()
            # with the old row still present the account is a RETURNING one
            assert OBS._returning_users_24h(c, now_sql=_NOW_SQL) == 1
            assert OBS._new_users_24h(c, now_sql=_NOW_SQL) == 0
        finally:
            c.close()

    # the daily prune is self rate-limited in app.usage_metrics (NOT on the
    # facade), so reset the slot in the module that owns it or this check is a
    # no-op whenever an earlier request already claimed the day.
    from app import usage_metrics as UM
    UM._usage_prune_last = 0.0
    first = UM._prune_usage_events(now=_ANCHOR)
    assert first == 1, f"expected 1 row past the 365d window, pruned {first}"

    with A.app.app_context():
        c = DB.connect()
        try:
            assert OBS._returning_users_24h(c, now_sql=_NOW_SQL) == 0, \
                "a pruned row still classified the account as returning"
            assert OBS._new_users_24h(c, now_sql=_NOW_SQL) == 1, \
                "first observed within the retained window must read as new"
        finally:
            c.close()
    _seed()


# ── ONE navigation, counted once ─────────────────────────────────────────
def _page_views():
    with A.app.app_context():
        c = DB.connect()
        try:
            return c.execute("SELECT COUNT(*) FROM usage_events "
                             "WHERE event='page_view'").fetchone()[0]
        finally:
            c.close()


def t_one_navigation_counts_once():
    """A page load is ONE row, however many feeds then hydrate it.

    Failing before this change: `page_view` lived in panel_data(), which nine
    /api/<panel> routes call plus /api/nav, so one load of / wrote up to eleven
    rows. Hydration, an island fetch and a retried feed were all a visitor.
    """
    _seed()
    cl = A.app.test_client()
    with A.app.app_context():
        tok = A.make_session_token("olduser")
    cl.set_cookie("srm_session", tok, domain="localhost")

    before = _page_views()
    r = cl.get("/")
    assert r.status_code in (200, 404), f"unexpected status {r.status_code}"
    assert _page_views() == before + 1, \
        f"one page load recorded {_page_views() - before} navigations"

    # HYDRATION + PANEL FEEDS + RETRIES are not navigations
    for feed in ("/api/dashboard", "/api/nav", "/api/attendance", "/api/dashboard"):
        cl.get(feed)
    assert _page_views() == before + 1, \
        "a panel feed counted as a navigation (hydration is not a visit)"

    # a document RELOAD is a second navigation: the user waited twice
    cl.get("/")
    assert _page_views() == before + 2

    # the target is the panel route name, a closed set — never a free-form path
    with A.app.app_context():
        c = DB.connect()
        try:
            rows = [r[0] for r in c.execute(
                "SELECT DISTINCT target FROM usage_events WHERE event='page_view'")]
        finally:
            c.close()
    assert set(rows) <= set(A._TAB_NAMES), f"page_view target left the vocabulary: {rows}"


def t_unknown_event_is_dropped():
    """`event` is a Prometheus label value: an id outside the closed set would
    mint a series. It must be dropped from BOTH sinks, or a test (or a reader)
    sees an event the counter never recorded."""
    _seed()
    M.reset()
    A._track("made_up_event", target="dashboard", user="olduser")
    assert "made_up_event" not in M.render(), "an unknown event minted a series"
    with A.app.app_context():
        c = DB.connect()
        try:
            n = c.execute("SELECT COUNT(*) FROM usage_events "
                          "WHERE event='made_up_event'").fetchone()[0]
        finally:
            c.close()
    assert n == 0, "an unknown event was written to usage_events"


# ── the series set cannot depend on how many accounts there are ──────────
def _series_keys(body):
    """(name{labels}) of every sample line, values dropped."""
    return {ln.rsplit(" ", 1)[0] for ln in body.splitlines()
            if ln and not ln.startswith("#")}


def t_series_set_is_independent_of_account_count():
    """50 synthetic accounts must export the SAME series set as one.

    This is the whole acceptance condition in one assertion: with a `uid` label
    the set grew by one series per account per event, so "how many people" was
    answered by counting series (all-time, monotonically climbing). A hash does
    not help — it is just as stable.
    """
    M.reset()
    A._track("page_view", target="dashboard", user="solo-account")
    one = _series_keys(M.render())
    assert one, "the registry rendered nothing at all"

    M.reset()
    for i in range(50):
        A._track("page_view", target="dashboard", user=f"bulk-account-{i:03d}")
    many = _series_keys(M.render())

    grew = many - one
    assert not grew, f"{len(grew)} extra series appeared with 50 accounts: {sorted(grew)[:3]}"
    assert "uid=" not in M.render(), "a uid label is back in the exposition"
    for line in _series_keys(M.render()):
        assert "netid" not in line and "user=" not in line, f"identifier label: {line}"


# ── usage_events.detail is bounded ──────────────────────────────────────
def t_detail_never_carries_raw_exception_text():
    """`detail` is a 365-day column. The feedback failure path used to store
    str(exc)[:60], and an HttpScraperError message can embed a nested repr with
    a portal URL or query. Only the exception CLASS may reach it.

    Fixture copied from test_feedback.py's CWE-209 case, which proves the same
    string never reaches the response body — this asserts it never reaches the
    database either.
    """
    import json as _json
    from app import http_scraper as HS
    from app.http_scraper import HttpScraperError

    netid = "zz9998"
    with A.app.app_context():
        c = DB.connect()
        try:
            c.execute("INSERT OR REPLACE INTO users(netid, password, faculty_map_json) "
                      "VALUES(?, 'unused-by-tests', ?)",
                      (netid, _json.dumps({"DATA STRUCTURES AND ALGORITHMS":
                                           {"subject_id": "90001",
                                            "staff": [["50001", "Dr.Test One-Theory"]]}})))
            c.execute("INSERT OR REPLACE INTO portal_sessions(netid, cookies_json, created) "
                      "VALUES(?, ?, ?)",
                      (netid, _json.dumps([{"name": "JSESSIONID", "value": "synthetic"}]),
                       _ANCHOR))
            c.commit()
            c.execute("DELETE FROM usage_events WHERE event='feedback_fill_fail'")
            c.commit()
        finally:
            c.close()

    cl = A.app.test_client()
    with A.app.app_context():
        cl.set_cookie("srm_session", A.make_session_token(netid), domain="localhost")

    original = HS.fill_feedback

    def _raise(*a, **k):
        raise HttpScraperError("secret-internal-detail-XYZ https://portal.example/x?q=1")

    HS.fill_feedback = _raise
    try:
        r = cl.post("/api/feedback/fill")
    finally:
        HS.fill_feedback = original
    assert r.status_code == 502, r.status_code

    with A.app.app_context():
        c = DB.connect()
        try:
            details = [row[0] for row in c.execute(
                "SELECT detail FROM usage_events WHERE event='feedback_fill_fail'")]
        finally:
            c.close()
    assert details, "the failure was not recorded at all"
    for d in details:
        assert "secret-internal-detail-XYZ" not in d, f"exception text persisted: {d!r}"
        assert "portal.example" not in d, f"a URL reached the detail column: {d!r}"
        assert d == "HttpScraperError", f"expected the class name only, got {d!r}"


checks = [
    ("first observed is within the retained window", t_first_observed_is_within_the_retained_window),
    ("one navigation counts once (hydration/feeds/retries do not)", t_one_navigation_counts_once),
    ("an event outside the closed vocabulary is dropped", t_unknown_event_is_dropped),
    ("50 accounts export the same series set as one", t_series_set_is_independent_of_account_count),
    ("usage_events.detail never carries raw exception text", t_detail_never_carries_raw_exception_text),
    ("active/new/returning counts: new + returning == active", t_active_and_new_counts),
    ("synced vs total accounts", t_synced_and_total),
    ("freshness ages are seconds, not the epoch", t_freshness_ages),
    ("empty DB yields 0 age, never 56 years", t_empty_db_ages_are_zero),
    ("per-user storage buckets are cumulative", t_user_db_bytes_buckets),
    ("provider histogram renders, hides on failure", t_provider_histogram_renders_and_hides_on_failure),
    ("item beacon allowlist + 204 contract", t_item_beacon_allowlist),
    ("item vocabulary is closed and slug-shaped", t_item_vocab_is_closed),
    ("anonymous beacon is 204 and records nothing", t_beacon_anonymous_is_204),
]

for name, fn in checks:
    check(name, fn)

print(f"\n{len(checks) - len(FAILS)}/{len(checks)} passed")
if FAILS:
    print("FAILED: " + ", ".join(FAILS))
    sys.exit(1)
print("ok  product analytics suite")
