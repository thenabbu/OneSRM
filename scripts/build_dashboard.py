#!/usr/bin/env python3
"""Generate the provisioned incident dashboard. Pass --check to detect drift."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ops/observability/grafana/dashboards/onesrm.json"
DS = {"type": "prometheus", "uid": "prometheus"}
RUNBOOK = "https://github.com/thenabbu/OneSRM/blob/main/docs/runbook.md"
WIDTH = 24
SCOPE = 'job="onesrm",env="prod"'
USER_ROUTES = 'route!~"/healthz|/internal/.*"'
UP = f"up{{{SCOPE}}}"
SCRAPE_AGE = f"time() - timestamp({UP})"
# Three 30s scrape intervals. The default Prometheus lookback can otherwise
# return an old sample as an instant value after ingestion stops.
RECENT_UP = f"({UP} and ({SCRAPE_AGE} <= 90))"
SCRAPING = f"({RECENT_UP} == 1)"
# Grafana uses the baseline color when a stat has no samples.
STAT_THRESHOLDS = [{"color": "gray", "value": None}, {"color": "green", "value": 0}]

panels = []
x = y = line_height = 0


def link(title, anchor):
    return {"title": title, "url": f"{RUNBOOK}#{anchor}", "targetBlank": True}


def row(panel_id, title):
    global x, y, line_height
    y += line_height
    panels.append({
        "id": panel_id, "type": "row", "title": title, "collapsed": False,
        "gridPos": {"h": 1, "w": WIDTH, "x": 0, "y": y}, "panels": [],
    })
    x, y, line_height = 0, y + 1, 0


def add(panel_id, title, description, targets, *, kind="timeseries", width=12,
        height=7, unit="short", no_value="No data", links=(), thresholds=None,
        values=None, mode="value", colors=None):
    global x, y, line_height
    if x + width > WIDTH:
        x, y, line_height = 0, y + line_height, 0
    instant = kind == "stat"
    defaults = {"unit": unit, "noValue": no_value}
    overrides = []
    if instant:
        defaults["color"] = {"mode": "thresholds"}
        defaults["thresholds"] = {"mode": "absolute", "steps": thresholds or STAT_THRESHOLDS}
        if values:
            defaults["mappings"] = [{"type": "value", "options": {
                str(value): {"text": label, "color": color, "index": index}
                for index, (value, (label, color)) in enumerate(values.items())
            }}]
        options = {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "textMode": mode, "colorMode": "value", "graphMode": "none",
            "orientation": "auto", "justifyMode": "center",
        }
    else:
        defaults["custom"] = {"lineWidth": 2, "fillOpacity": 8, "showPoints": "never",
                              "spanNulls": False}
        if colors:
            overrides = [
                {"matcher": {"id": "byRegexp", "options": pattern},
                 "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]}
                for pattern, color in colors.items()
            ]
        options = {
            "legend": {"displayMode": "list", "placement": "bottom", "calcs": []},
            "tooltip": {"mode": "multi", "sort": "desc"},
        }
    panels.append({
        "id": panel_id, "type": kind, "title": title, "description": description,
        "gridPos": {"h": height, "w": width, "x": x, "y": y}, "datasource": DS,
        "links": list(links),
        "fieldConfig": {"defaults": defaults, "overrides": overrides}, "options": options,
        "targets": [
            {"expr": expr, "legendFormat": legend, "refId": chr(65 + i),
             "datasource": DS, "instant": instant, "range": not instant}
            for i, (expr, legend) in enumerate(targets)
        ],
    })
    x += width
    line_height = max(line_height, height)


def metric(name, filters=""):
    labels = f"{SCOPE},{filters}" if filters else SCOPE
    return f"onesrm_{name}{{{labels}}}"


def current(expr):
    # Keep historical points only where the production scrape was healthy at
    # that evaluation step. This also keeps an instant count from looking
    # healthy during a scrape outage.
    return f"({expr}) and on () {SCRAPING}"


def increase(name, labels="", *, filters="", window="15m"):
    grouping = f" by ({labels})" if labels else ""
    return current(f"sum{grouping} (increase({metric(name, filters)}[{window}]))")


def p95(name, labels="", filters=""):
    buckets = metric(f"{name}_bucket", filters)
    count = metric(f"{name}_count", filters)
    group = f" by ({labels})" if labels else ""
    histogram = f"histogram_quantile(0.95, sum by (le{', ' + labels if labels else ''}) (rate({buckets}[15m])))"
    # A seen histogram stays registered with zero observations in an idle
    # window. With no observations there is no latency percentile.
    return current(f"{histogram} and (sum{group} (increase({count}[15m])) > 0)")


def age(name, filters="", *, never=False):
    gauge = metric(name, filters)
    expr = f"(time() - {gauge}) and ({gauge} > 0)"
    if never:
        expr = f"({expr}) or (({gauge} == 0) - 1)"
    return current(expr)


COUNTS = ("Counts are rolling 15m estimates. A zero on a seen series means idle "
          "for that outcome. A new series needs two samples, so gaps also occur before the first observation.")
OUTCOMES = {"/^(ok|fresh|parsed|committed)$/": "green",
            "/^(bad_credentials|upstream_reject|transport_failure|unexpected|failed|error|aborted)$/": "red",
            "/^(cached|valid_empty)$/": "blue",
            "/^(local_refusal|refused|partial|unclassified)$/": "orange"}

row(31, "Production · Prometheus")
add(32, "App scrape",
    "Current production /internal/metrics scrape. A failed scrape can mean app, transport or token failure. "
    "Stale means the last sample is more than 90 seconds old. A missing target needs a scrape configuration check.",
    [(f"{RECENT_UP} or (({SCRAPE_AGE} > 90) * 0 + 2) or (absent({UP}) + 2)", "Scrape")],
    kind="stat", width=6, height=4,
    values={0: ("Scrape failed", "red"), 1: ("Scrape OK", "green"),
            2: ("Stale sample", "orange"), 3: ("Target missing", "red")},
    links=[link("Failed scrape", "onesrmappdown"), link("Missing scrape target", "onesrmapptargetmissing")])
WATCHDOG = 'ALERTS{alertname="Watchdog",alertstate="firing",severity="heartbeat"}'
add(64, "Observer rule",
    "Fresh local Watchdog evaluation in Prometheus. Check the independent missed-ping receiver "
    "for Alertmanager delivery or observer-host loss, and the off-box probe for public availability.",
    [(f"{WATCHDOG} and (time() - timestamp({WATCHDOG}) <= 90)", "Watchdog")],
    kind="stat", width=6, height=4, no_value="No rule sample",
    values={1: ("Watchdog firing", "green")},
    links=[link("Off-box probe and heartbeat receiver", "independent-checks-off-box-probe-and-watchdog")])
add(33, "Push tick age",
    "Time since the scheduler last completed a tick. It should call every minute. "
    "Over five minutes is stale. Never completed means the timestamp is still zero since app start.",
    [(age("push_tick_last_success_timestamp_seconds", never=True), "Completed tick")],
    kind="stat", width=6, height=4, unit="s",
    values={-1: ("Never completed", "orange")},
    thresholds=[*STAT_THRESHOLDS, {"color": "orange", "value": 120}, {"color": "red", "value": 300}],
    links=[link("Stale tick", "onesrmpushtickstale"), link("First tick missing", "onesrmpushneverticked")])
add(65, "Push delivery",
    "Ready requires live mode and VAPID configuration. Check delivery outcomes for provider acceptance.",
    [(current(metric("push_ready")), "Delivery")], kind="stat", width=6, height=4,
    values={0: ("Not ready", "orange"), 1: ("Ready", "green")},
    links=[link("Delivery readiness", "onesrmpushdeliverynotready"),
           link("Unexpected push mode", "onesrmpushmodemismatch")])

add(66, "Login outcomes", "Terminal outcomes for accepted login attempts. "
    "Upstream rejection means the portal replied. Transport failure means it did not. " + COUNTS,
    [(increase("operation_total", "outcome", filters='operation="login"'), "{{outcome}}")],
    colors=OUTCOMES, links=[link("Portal cooldown", "portal-cooldown-handling")])
add(67, "Manual refresh outcomes", "Terminal outcomes of user-requested refreshes. "
    "Cached and partial explain a reply that reused stored data. " + COUNTS,
    [(increase("operation_total", "outcome", filters='operation="refresh"'), "{{outcome}}")],
    colors=OUTCOMES, links=[link("Sync failures", "onesrmsyncfailureratiohigh"),
                           link("Concurrent refresh rejections", "onesrmscrapelockrejectionsburst")])
add(68, "Served freshness by feature", "Status of the payload actually rendered, by its own data clock. "
    "Valid empty is still within TTL. Unknown means no usable clock. " + COUNTS,
    [(increase("feature_responses_total", "feature, freshness"), "{{feature}} · {{freshness}}")],
    width=24, colors={"/ · fresh$/": "green", "/ · stale$/": "orange",
                      "/ · missing$/": "red", "/ · valid_empty$/": "blue", "/ · unknown$/": "purple"},
    links=[link("Served freshness metric", "observability-canary-and-metrics")])

row(13, "User wait and served cache")
for panel_id, operation, title in [(14, "login", "Login wait p95"), (15, "refresh", "Manual refresh wait p95")]:
    add(panel_id, title, "Wall time to the terminal result by outcome, including time spent waiting. "
        "Each point uses 15m of observations.",
        [(p95("operation_duration_seconds", "outcome", f'operation="{operation}"'), "{{outcome}}")],
        unit="s", colors=OUTCOMES)
add(69, "Served refresh cache age p95", "Age of the stored payload returned on cache-hit refreshes. "
    "Each point uses 15m of cache hits.", [(p95("refresh_cache_age_seconds"), "Cache age p95")], unit="s")
add(70, "Refresh lock wait p95", "Time waiting for the in-flight refresh of the same account. "
    "Each point uses 15m of lock wait observations.",
    [(p95("refresh_lock_wait_seconds"), "Lock wait p95")], unit="s",
    links=[link("Concurrent refresh rejections", "onesrmscrapelockrejectionsburst")])

row(45, "Background work and portal parsing")
add(71, "Automatic refresh outcomes", "Background stale-refresh attempts. " + COUNTS,
    [(increase("operation_total", "outcome", filters='operation="refresh_auto"'), "{{outcome}}")],
    colors=OUTCOMES)
add(18, "Sync phase duration p95", "Elapsed work in portal, SCOPE and persist phases. "
    "Each point uses 15m of observations.",
    [(p95("sync_phase_duration_seconds", "phase"), "{{phase}}")], unit="s",
    links=[link("Slow syncs", "onesrmsyncp95tooslow")])
add(47, "Sync error classes", COUNTS,
    [(increase("sync_total", "error", filters='result="error"'), "{{error}}")],
    links=[link("Sync failures", "onesrmsyncfailureratiohigh")])
add(34, "Portal cooldown remaining", "Time until the portal budget reopens. Zero means the gate is open.",
    [(current(metric("portal_cooldown_seconds")), "Remaining")], kind="stat", unit="s",
    thresholds=[*STAT_THRESHOLDS, {"color": "orange", "value": 0.001}],
    links=[link("Portal cooldown response", "onesrmportalcooldownactive")])
add(50, "Portal parse-empty by page", "No usable records from a portal parse. Some pages can be "
    "legitimately empty. Repeated empties on a normally populated page warrant a parser check. " + COUNTS,
    [(increase("parse_empty_total", "page, pipeline"), "{{page}} · {{pipeline}}")],
    links=[link("Repeated empty parses", "onesrmparseempty")])
add(72, "Typed portal parse outcomes", "The fee parser emits typed outcomes today. "
    "Valid empty means the markup confirmed zero dues. Failed means it did not produce a usable payload. " + COUNTS,
    [(increase("parse_total", "feature, outcome", filters='source="portal"'), "{{feature}} · {{outcome}}")],
    links=[link("Portal parser investigation", "onesrmparseempty")])

row(38, "HTTP and dependencies")
add(39, "User HTTP requests / min", "Matched status class. Health checks and internal routes are excluded.",
    [(current(f"sum by (status_class) (rate({metric('http_requests_total', USER_ROUTES)}[5m])) * 60"),
      "{{status_class}}")], links=[link("User-facing HTTP errors", "onesrmhttp5xxratiohigh")])
add(43, "User HTTP 5xx by route", "Matched route rule. Health checks and internal routes are excluded. " + COUNTS,
    [(increase("http_requests_total", "route", filters=f'status_class="5xx",{USER_ROUTES}'), "{{route}}")],
    links=[link("User-facing HTTP errors", "onesrmhttp5xxratiohigh")])
add(56, "SCOPE call outcomes", "The SDK reports HTTP failures, network failures and unusable "
    "replies as transport_error. Use the app logs to identify the cause. " + COUNTS,
    [(increase("scope_calls_total", "outcome"), "{{outcome}}")])
add(57, "SCOPE call latency p95", "Endpoint round-trip latency. Each point uses 15m of observations.",
    [(p95("scope_call_duration_seconds"), "SCOPE p95")], unit="s")

row(59, "Push scheduler and delivery")
add(73, "Push invocation age", "Time since the last authenticated call reached the app. Compare with completed tick age.",
    [(age("push_tick_last_invocation_timestamp_seconds", never=True), "Last invocation")],
    kind="stat", height=4, unit="s",
    values={-1: ("Never invoked", "orange")},
    thresholds=[*STAT_THRESHOLDS, {"color": "orange", "value": 120}, {"color": "red", "value": 300}],
    links=[link("Scheduler and invocation", "onesrmpushtickstale")])
add(74, "Push mode", "Current mode of the production app.",
    [(current(metric("push_mode")), "{{mode}}")], kind="stat", height=4, mode="name",
    links=[link("Expected mode", "onesrmpushmodemismatch")])
add(60, "Push provider outcomes", "Outcomes of send attempts. OK means provider acceptance. " + COUNTS,
    [(increase("push_send_total", "outcome"), "{{outcome}}")], colors=OUTCOMES)
add(63, "Push tick outcomes", "Terminal outcomes of authenticated scheduler calls. " + COUNTS,
    [(increase("push_tick_total", "outcome"), "{{outcome}}")], colors=OUTCOMES)

row(23, "Collector and resources")
add(75, "DB collector result", "Verdict of the last DB sample. Compare with the age next to it. "
    "A failed collector can leave DB measurements absent.",
    [(current(metric("collector_ok", 'collector="db"')), "DB collector")],
    kind="stat", height=4, values={0: ("Sample failed", "red"), 1: ("Sample OK", "green")},
    links=[link("Failed sample", "onesrmcollectorfailing"),
           link("Collector never sampled", "onesrmcollectorneversampled")])
add(76, "DB collector sample age", "Time since the last successful DB sample. "
    "A successful verdict older than ten minutes indicates a stalled collector.",
    [(age("collector_last_success_timestamp_seconds", 'collector="db"'), "Last OK sample")],
    kind="stat", height=4, unit="s",
    thresholds=[*STAT_THRESHOLDS, {"color": "red", "value": 600}],
    links=[link("Stalled sampler", "onesrmcollectorstalled")])
# The sampler can stop while its last successful snapshot remains exposed.
collector_time = metric("collector_last_success_timestamp_seconds", 'collector="db"')
collector_ok = metric("collector_ok", 'collector="db"')
db_current = f"({collector_ok} == 1) and (time() - {collector_time} <= 600)"
add(37, "DB and WAL size", "Stored SQLite pages and the write-ahead log. A zero WAL is a real measurement.",
    [(current(f"{metric(name)} and on (job, env, instance) ({db_current})"), label)
     for name, label in [("db_size_bytes", "Database"), ("db_wal_bytes", "WAL")]],
    unit="bytes", links=[link("WAL growth investigation", "onesrmwalgrowing")])
add(35, "Process RSS", "Resident memory of the application process.",
    [(current(metric("process_rss_bytes")), "RSS")], unit="bytes")

dashboard = {
    "uid": "onesrm-observability",
    "title": "OneSRM",
    "description": "Production incident triage with the provisioned Prometheus datasource. "
                   "Opens on the last hour with 30s refresh.",
    "tags": ["onesrm", "observability"],
    "timezone": "browser",
    "schemaVersion": 39,
    "version": 3,
    "editable": False,
    "graphTooltip": 1,
    "time": {"from": "now-1h", "to": "now"},
    "refresh": "30s",
    "panels": panels,
    "links": [
        {"type": "link", **link("Runbook", "observability-stack-optional")},
        {"type": "link", **link("Verify deployed revision", "verify-a-release")},
        {"type": "link", **link("Check off-host backup", "daily-off-host-encrypted-backup")},
    ],
}

output = json.dumps(dashboard, indent=2) + "\n"
if "--check" in sys.argv:
    if not OUT.exists() or OUT.read_text() != output:
        sys.exit(f"STALE: {OUT} does not match scripts/build_dashboard.py")
    print("dashboard JSON is current")
else:
    OUT.write_text(output)
    print(f"wrote {OUT} — {len(panels)} panels")
