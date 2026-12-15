"""In-process observability: thread-safe counters, timers and gauges.

`GET /internal/metrics` renders this as Prometheus text (secret-header auth,
same contract as /internal/push/tick — see app.app).

The exposition is the official prometheus_client behind this module's producer
API (`inc` / `observe` / `get` / `gauge` / `gauge_family` /
`histogram_provider` / `reset`), so every producer in app/ is unchanged:
counters and recorded histograms are prometheus_client instruments on ONE
private CollectorRegistry; gauges, gauge families and provided histograms are
custom collectors, because a provider that answers None must render NOTHING
(an unreadable source must never publish a zero shaped like data).
One label set per metric name: prometheus_client rejects a second one, and
every call site in app/ was checked to use exactly one.
Reset keeps gauge/provided collectors registered on purpose - they are
callbacks into the DB/process, not accumulated data (see reset()).

ponytail: gunicorn runs a single gthread worker for this app, so process-local
IS the whole picture; a multi-worker deploy would need an aggregating store
(StatsD / Pushgateway) — that is the upgrade path, not an abstraction shipped
now.
"""
import re
import threading

import prometheus_client as pc
from prometheus_client.core import GaugeMetricFamily, Metric

# A counter/histogram otherwise also exposes a `<name>_created` time series.
# Nothing reads those, and they would double the series count of a scrape whose
# size we now watch (onesrm_scrape_size_bytes).
pc.disable_created_metrics()

_REGISTRY = pc.CollectorRegistry()
_lock = threading.Lock()

_counters = {}        # name -> (Counter, labelnames)
_hists = {}           # name -> (Histogram, labelnames)
_gauges = {}          # name -> callable() -> float | None
_gauge_fams = {}      # name -> callable() -> [((label, value), ...), ...] | None
_provided_hists = {}  # name -> (callable() -> [cumulative counts] | None, buckets)
_collectors = {}      # name -> the custom collector registered for it

# duration buckets (seconds): syncs run ~2s warm .. 150s (pipeline deadline)
DURATION_BUCKETS = (1, 2, 5, 10, 20, 30, 60, 90, 120, 150)
# captcha attempts per login: 0 (rejected before any submit) .. 5
ATTEMPT_BUCKETS = (0, 1, 2, 3, 4, 5)

_BUCKET_SETS = {
    "onesrm_sync_duration_seconds": DURATION_BUCKETS,
    "onesrm_captcha_attempts_per_login": ATTEMPT_BUCKETS,
    # HTTP request latency: healthchecks land <10ms, dashboard renders 10-300ms,
    # a sync-backed refresh runs 2-150s. One bucket set spans all three so a
    # single histogram answers "how slow is anything" without label-splitting
    # the bucket layout.
    "onesrm_http_request_duration_seconds": (0.005, 0.01, 0.025, 0.05, 0.1,
                                              0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 150),
    # scope round trips: warm 150-400ms, cold 1-3s, timeout 30s
    "onesrm_scope_call_duration_seconds": (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 15, 30),
    # portal page fetches: each is one HTTP GET through the egress proxy
    "onesrm_portal_fetch_duration_seconds": (0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60),
    # sqlite statements: a healthy read is <1ms, a busy write can hit seconds
    "onesrm_db_query_duration_seconds": (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.5, 1, 5),
    # push delivery: the push service either answers fast or times out at 5s
    "onesrm_push_send_duration_seconds": (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10),
    # one sync split by data source: portal JSP pages vs SCOPE vs local
    # parse/persist. Answers "who is the sync actually waiting on".
    "onesrm_sync_phase_duration_seconds": (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2,
                                            5, 10, 20, 30, 60, 90, 150),
    # time from page request to first byte, per tab
    "onesrm_tab_render_duration_seconds": (0.005, 0.01, 0.025, 0.05, 0.1,
                                            0.25, 0.5, 1, 2.5, 5),
    # per-op SCOPE cost. Same scale as the whole-run set but finer at the
    # top: five ops legitimately take 5.6-13s each while the rest are sub-800ms,
    # and one bucket layout has to distinguish those two populations.
    "onesrm_scope_op_duration_seconds": (0.05, 0.1, 0.25, 0.5, 0.8, 1, 2, 3,
                                          5, 8, 10, 15, 30),
    # One terminal outcome per accepted login/refresh attempt: the same
    # histogram answers "how long did the student wait" split by what they got.
    # A cold login runs 0.5-150s, a cache-hit refresh answers in <10ms, so one
    # bucket set has to span both.
    "onesrm_operation_duration_seconds": (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 3,
                                          5, 8, 12, 20, 30, 45, 60, 90, 150),
    # how old the data behind a cache-hit refresh was (SYNC_MIN_INTERVAL_S is
    # 300s; the top buckets cover a window left wide open by ops)
    "onesrm_refresh_cache_age_seconds": (1, 5, 15, 30, 60, 120, 180, 300, 600,
                                         1800, 3600, 7200, 86400),
    # wait for an in-flight sync of the same account, BEFORE any work starts
    "onesrm_refresh_lock_wait_seconds": (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5,
                                         10, 30, 60),
    # Total span of one visit: first request of a session to the last one
    # before the gap exceeds SESSION_GAP_S. Open-ended at the top because a
    # tab left open all afternoon is real, not an error.
    "onesrm_user_session_span_seconds": (60, 120, 300, 600, 900, 1800, 3600,
                                          7200, 14400, 28800),
    # rendering GET /internal/metrics itself: a cached snapshot render is
    # milliseconds; anything near a second means the scrape left the cache.
    "onesrm_scrape_duration_seconds": (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
}

# HELP for every series. A name with no entry falls back to its own name — the
# test probes register one-off series and must not need an entry here.
_HELP = {
    "onesrm_active_users_total": "Page-relevant events per opaque user handle.",
    "onesrm_browser_health_dropped_total": "Browser health samples refused, by reason.",
    "onesrm_browser_health_total": "Browser boot samples by route and outcome.",
    "onesrm_db_queries_total": "SQLite statements by leading verb.",
    "onesrm_events_total": "Tracker events recorded, by event/target/uid.",
    "onesrm_helper_zip_total": "Helper ZIP archives finished, by class and provider scope.",
    "onesrm_http_requests_total": "HTTP responses by route template, method and status class.",
    "onesrm_item_views_total": "In-tab item interactions by item and tab.",
    "onesrm_parse_empty_total": "Portal pages parsed with nothing usable, by page and pipeline.",
    "onesrm_parse_total": "Portal parses by feature and outcome (valid_empty is not a failure).",
    "onesrm_operation_total": "Accepted login/refresh attempts by operation and terminal outcome.",
    "onesrm_operation_duration_seconds": "Wall time to a terminal outcome, by operation and outcome.",
    "onesrm_refresh_cache_age_seconds": "Age of the stored data a cache-hit refresh served.",
    "onesrm_refresh_lock_wait_seconds": "Refresh wait for an in-flight sync of the same account.",
    "onesrm_preflight_total": "Login preflights by fate (ready/wasted/consumed/busy/failed).",
    "onesrm_push_reminders_claimed_total": "New reminder occurrences claimed (one per due batch item).",
    "onesrm_push_send_total": "Push send attempts by outcome class.",
    "onesrm_push_tick_total": "Authenticated push tick invocations by result.",
    "onesrm_scope_calls_total": "SCOPE backend calls by operation and outcome.",
    "onesrm_scope_op_total": "SCOPE sync operations by operation and outcome.",
    "onesrm_scope_result_total": "SCOPE sync runs by terminal result (committed = blob written).",
    "onesrm_scope_breakup_result_total": "SCOPE mark-breakup pass by result, separate from the marks payload.",
    "onesrm_feature_responses_total": "Feature data served, by feature and freshness.",
    "onesrm_fallback_served_total": "Feature data served, by feature and source.",
    "onesrm_scrape_lock_rejections_total": "Refused concurrent scrapes by operation.",
    "onesrm_sync_cached_total": "Syncs answered from the cached sync result.",
    "onesrm_sync_joined_total": "Syncs parked on an in-flight sync instead of starting one.",
    "onesrm_sync_phase_ops_total": "SCOPE operations per sync phase, bucketed.",
    "onesrm_sync_total": "Completed syncs by pipeline, result and error class.",
    "onesrm_captcha_attempts_per_login": "CAPTCHA attempts per login, by pipeline.",
    "onesrm_db_query_duration_seconds": "SQLite statement latency, by verb.",
    "onesrm_http_request_duration_seconds": "HTTP handler duration by route template and method.",
    "onesrm_push_send_duration_seconds": "Push provider call latency by outcome.",
    "onesrm_scope_call_duration_seconds": "SCOPE round-trip latency by operation.",
    "onesrm_scope_op_duration_seconds": "Per-operation SCOPE latency inside a sync.",
    "onesrm_sync_duration_seconds": "Whole sync wall time by pipeline.",
    "onesrm_sync_phase_duration_seconds": "Sync time split by phase (portal/scope/persist).",
    "onesrm_tab_render_duration_seconds": "Time from tab request to first byte, by tab.",
    "onesrm_user_session_span_seconds": "Span of one visit, from first to last activity.",
    "onesrm_scrape_duration_seconds": "Time to render GET /internal/metrics (last scrape).",
    "onesrm_scrape_size_bytes": "Body size of the last GET /internal/metrics render.",
    "onesrm_process_rss_bytes": "Resident set size of the app process.",
    "onesrm_process_threads": "Thread count of the app process.",
    "onesrm_db_size_bytes": "SQLite database size (page_count * page_size).",
    "onesrm_db_wal_bytes": "SQLite WAL file size on disk.",
    "onesrm_rows_users": "Rows in users.",
    "onesrm_rows_push_subscriptions": "Rows in push_subscriptions.",
    "onesrm_rows_push_sent_log": "Rows in push_sent_log.",
    "onesrm_rows_usage_events": "Rows in usage_events.",
    "onesrm_users_total": "Rows in users (distinct accounts).",
    "onesrm_users_synced_total": "Accounts that have synced at least once.",
    "onesrm_auth_sessions_active": "Live web sessions within the session age window.",
    "onesrm_users_active_24h": "Distinct users with a usage event in the last 24h.",
    "onesrm_users_active_7d": "Distinct users with a usage event in the last 7d.",
    "onesrm_users_new_24h": "Users whose first usage event was in the last 24h.",
    "onesrm_users_new_7d": "Users whose first usage event was in the last 7d.",
    "onesrm_users_returning_24h": "Active in 24h, but not first-timers.",
    "onesrm_last_sync_age_seconds": "Seconds since any user last completed a sync.",
    "onesrm_last_usage_event_age_seconds": "Seconds since the newest usage event.",
    "onesrm_portal_cooldown_seconds": "Remaining portal cooldown after failures.",
    "onesrm_push_tick_last_success_timestamp_seconds": "Unix time of the last successful push tick.",
    "onesrm_push_tick_last_invocation_timestamp_seconds": "Unix time of the last authenticated tick invocation.",
    "onesrm_push_mode": "Configured push mode (one series is 1).",
    "onesrm_push_expected_mode": "Operator-declared push mode, when PUSH_EXPECTED_MODE is set.",
    "onesrm_push_mode_mismatch": "1 when the configured mode differs from the expected mode.",
    "onesrm_push_configured": "1 when the VAPID key pair and subject are all set.",
    "onesrm_push_ready": "1 when live mode and VAPID keys are both present.",
    "onesrm_push_tick_items": "Counts from the last completed tick, by disposition.",
    "onesrm_activity_by_hour": "Distinct users active in each IST hour of the last 7 days.",
    "onesrm_user_db_bytes": "Users by stored-row size (cumulative buckets).",
    "onesrm_collector_ok": "Collector health: 1 = last sample succeeded, 0 = failed.",
    "onesrm_collector_last_success_timestamp_seconds": "Unix time of the collector's last successful sample.",
    "onesrm_faculty_refresh_total": "Faculty mirror refresh outcomes by stage: attempt, rejected, committed or failed.",
    "onesrm_faculty_detail_coverage_ratio": "Share of present faculty rows whose freshness clock is backed by a stored profile.",
}


def _help(name):
    return _HELP.get(name, name)


def _counter(name, labels):
    key = tuple(sorted(labels))
    with _lock:
        got = _counters.get(name)
        if got is None:
            got = _counters[name] = (
                pc.Counter(name, _help(name), key, registry=_REGISTRY), key)
        return got


def _hist(name, labels):
    key = tuple(sorted(labels))
    with _lock:
        got = _hists.get(name)
        if got is None:
            got = _hists[name] = (
                pc.Histogram(name, _help(name), key,
                             buckets=_BUCKET_SETS.get(name, DURATION_BUCKETS),
                             registry=_REGISTRY), key)
        return got


def inc(name, **labels):
    """Counter +1 (thread-safe). Telemetry never raises into its caller."""
    try:
        m, names = _counter(name, labels)
        (m.labels(**labels) if names else m).inc()
    except Exception:
        pass


def get(name, **labels):
    """Current counter value (0 when never incremented)."""
    v = _REGISTRY.get_sample_value(name, {k: str(x) for k, x in labels.items()})
    return int(v or 0)


def observe(name, value, **labels):
    """Record one value into a histogram bucket set (thread-safe)."""
    try:
        m, names = _hist(name, labels)
        (m.labels(**labels) if names else m).observe(float(value))
    except Exception:
        pass


def hist_count(name, **labels):
    """Observations recorded for one histogram series."""
    v = _REGISTRY.get_sample_value(name + "_count",
                                   {k: str(x) for k, x in labels.items()})
    return int(v or 0)


class _GaugeCollector:
    """A gauge whose value is a callable; None (or a raise) = no series."""

    def __init__(self, name, fn):
        self.name, self.fn = name, fn

    def collect(self):
        try:
            v = float(self.fn())
        except Exception:
            return
        yield GaugeMetricFamily(self.name, _help(self.name), value=v)


class _FamilyCollector:
    """A LABELLED gauge provider: fn() -> [((label, value), ...), ...] | None.

    None renders nothing at all — publishing zero for every label would read
    as "nobody was ever active at any hour", which is a lie shaped like data.
    """

    def __init__(self, name, fn):
        self.name, self.fn = name, fn

    def collect(self):
        try:
            series = self.fn()
        except Exception:
            series = None
        if not series:
            return
        keys = sorted({k for item in series for k, _ in item[0]})
        fam = GaugeMetricFamily(self.name, _help(self.name), labels=keys)
        for labels, v in series:
            d = dict(labels)
            fam.add_metric([d.get(k, "") for k in keys], float(v))
        yield fam


def _le(v):
    """Bucket boundary as the previous exposition wrote it: 1, not 1.0."""
    return str(int(v)) if float(v).is_integer() else str(v)


class _HistogramProvider:
    """A render-time HISTOGRAM provider: cumulative counts per bucket, or None.

    Exists for distributions computed on demand from a table — per-user
    storage today — where recording observations per-request would put a write
    on a student's path for a number only a scrape ever reads.
    """

    def __init__(self, name, fn, buckets):
        self.name, self.fn, self.buckets = name, fn, tuple(buckets)

    def collect(self):
        try:
            counts = self.fn()
        except Exception:
            counts = None
        if not counts or len(counts) != len(self.buckets):
            return
        m = Metric(self.name, _help(self.name), "histogram")
        for le, n in zip(self.buckets, counts):
            m.add_sample(self.name + "_bucket", {"le": _le(le)}, n)
        m.add_sample(self.name + "_bucket", {"le": "+Inf"}, counts[-1])
        m.add_sample(self.name + "_count", {}, counts[-1])
        yield m


def _register(name, collector):
    """Register (or replace) the one collector for a series name."""
    with _lock:
        old = _collectors.pop(name, None)
        if old is not None:
            _REGISTRY.unregister(old)
        _collectors[name] = collector
        _REGISTRY.register(collector)


def gauge(name, fn):
    """Register a render-time gauge provider. Keep fn cheap and re-entrant-free
    (it runs once per scrape, and must not assume ordering). None or a raise
    renders NO series — an unreadable source has no value to publish."""
    with _lock:
        _gauges[name] = fn
    _register(name, _GaugeCollector(name, fn))


def gauge_family(name, fn):
    """Register a LABELLED gauge provider: fn() -> [((label, value), ...), ...].

    Same contract as gauge(), one level up: fn runs once per scrape, must be
    cheap, and must return None rather than an empty list when the source could
    not be read.
    """
    with _lock:
        _gauge_fams[name] = fn
    _register(name, _FamilyCollector(name, fn))


def histogram_provider(name, fn, buckets):
    """Register a render-time HISTOGRAM provider returning CUMULATIVE counts,
    one per bucket in `buckets`, or None when the source could not be read."""
    with _lock:
        _provided_hists[name] = (fn, tuple(buckets))
    _register(name, _HistogramProvider(name, fn, buckets))


def reset():
    """Drop every RECORDED series (tests only).

    Gauges and provider histograms are left registered on purpose: they are
    callbacks into the DB/process, not accumulated data, and unregistering
    them would silently blank every process panel for the rest of the
    process's life after a single test called reset().
    """
    with _lock:
        for metric, _names in _counters.values():
            _REGISTRY.unregister(metric)
        _counters.clear()
        for metric, _names in _hists.values():
            _REGISTRY.unregister(metric)
        _hists.clear()


def _num(text):
    """Re-emit sample values with Python's float formatting.

    prometheus_client writes Go-style floats (`1.79225e+09`, `1.0`); the
    previous exposition wrote `1792250000.0` and `1`. Prometheus parses both,
    but existing tests and operators compare the text, and a timestamp that
    suddenly reads as 1.79225e+09 is a change nobody asked for. Counters and
    histogram buckets/counts are integers; everything else is a float.
    """
    out, kind = [], None
    for ln in text.splitlines():
        if ln.startswith("# TYPE "):
            kind = ln.rsplit(" ", 1)[1]
        elif kind is not None and not ln.startswith("#"):
            name, _, val = ln.rpartition(" ")
            try:
                if kind == "counter" or name.endswith(("_bucket", "_count")):
                    val = str(int(float(val)))
                else:
                    val = str(float(val))
            except ValueError:
                pass
            if name.endswith("_bucket"):
                name = re.sub(r'le="(\d+)\.0"', r'le="\1"', name)
            ln = name + " " + val
        out.append(ln)
    return "\n".join(out) + ("\n" if out else "")


def render():
    """Prometheus text exposition (v0.0.4): counters, histograms, gauges."""
    return _num(pc.generate_latest(_REGISTRY).decode("utf-8"))
