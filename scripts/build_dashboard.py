#!/usr/bin/env python3
"""Generate the OneSRM Grafana dashboard JSON from a compact table.

Why a generator: the dashboard is ~45 panels across 6 subsystem rows, and
hand-editing that JSON drifts panel ids, gridPos collisions and refIds. One
row per subsystem here, one call to `add()` per panel, and the output is
deterministic — so `python3 scripts/build_dashboard.py --check` in CI can
prove the committed JSON matches this file.

Usage:
    python3 scripts/build_dashboard.py            # write the JSON
    python3 scripts/build_dashboard.py --check    # exit 1 if stale
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ops/observability/grafana/dashboards/onesrm.json"
DS = {"type": "prometheus", "uid": "prometheus"}

W = 24  # Grafana grid width

panels = []
_pid = [0]
# layout cursor, shared by row() and add():
#   _line   — y of the line of panels currently being filled
#   _used   — grid columns consumed on that line
#   _line_h — tallest panel on that line (where the next line starts)
_line = [0]
_used = [0]
_line_h = [0]


def _nid():
    _pid[0] += 1
    return _pid[0]


def row(title, desc=""):
    """A collapsible subsection. Rows let the operator collapse everything
    that is not currently in question instead of scrolling past it.

    Closes the current line: the row sits below every panel written so far.
    """
    _line[0] += _line_h[0]
    _used[0] = 0
    _line_h[0] = 0
    panels.append({
        "id": _nid(), "type": "row", "title": title, "description": desc,
        "collapsed": False, "gridPos": {"h": 1, "w": W, "x": 0, "y": _line[0]},
        "panels": [],
    })
    _line[0] += 1


def add(title, desc, targets, kind="timeseries", w=12, h=8, unit="short",
        legend="bottom", stack=False, thresholds=None, instant=False,
        stat_calc="lastNotNull", calcs=("mean", "max", "lastNotNull")):
    """One panel in the current row, flowing left-to-right and wrapping.

    Layout cursor: `_line` is the y of the current line of panels, `_used`
    the x consumed on it, `_line_h` the tallest panel on it so far. A panel
    that does not fit wraps to a new line, and the new line starts below the
    tallest panel of the line just finished.
    """
    if _used[0] + w > W:                      # wrap to a fresh line
        _line[0] += _line_h[0]
        _used[0] = 0
        _line_h[0] = 0
    y = _line[0]
    used = _used[0]
    _used[0] += w
    _line_h[0] = max(_line_h[0], h)
    custom = {"drawStyle": "line", "lineWidth": 1, "fillOpacity": 8,
              "showPoints": "never"}
    if stack:
        custom.update({"drawStyle": "bars", "fillOpacity": 60, "stacking": {"mode": "normal"}})
    defaults = {"unit": unit, "custom": custom}
    if thresholds:
        defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
        defaults["color"] = {"mode": "thresholds"}
    ts_targets = []
    for i, (expr, leg) in enumerate(targets):
        t = {"expr": expr, "legendFormat": leg, "refId": chr(65 + i), "datasource": DS}
        if instant or kind in ("stat", "table"):
            # instant=True means "evaluate once, now". Setting range=True
            # alongside it makes Grafana pull the whole window, and a series
            # left over from a previous container build then renders as a
            # SECOND value in the tile (observed: Process RSS showing both
            # 109MiB and 98MiB). A stat tile wants one number: instant only.
            t["instant"] = True
            t["range"] = False
        ts_targets.append(t)
    opts = {"legend": {"displayMode": "table" if kind != "stat" else "list",
                       "placement": legend, "calcs": list(calcs)},
            "tooltip": {"mode": "multi", "sort": "desc"}}
    if kind in ("stat", "gauge"):
        opts = {"reduceOptions": {"calcs": [stat_calc], "fields": "", "values": False},
                "orientation": "auto", "textMode": "auto",
                "colorMode": "background" if kind == "stat" else "value",
                "graphMode": "none"}
    elif kind == "barchart":
        # Hour-of-day answers want a clock face, not a timeline: bars standing on
        # a category axis read as "this hour is busy", a line over time reads as
        # "the site was busy on Tuesday". No time axis, so no relative time —
        # the panel is one instant query.
        opts = {"xField": "hour", "orientation": "vertical",
                "showValue": "auto", "barWidth": 0.8,
                "legend": {"showLegend": False, "displayMode": "list",
                           "placement": "bottom", "calcs": []},
                "tooltip": {"mode": "single", "sort": "none"}}
        custom["lineWidth"] = 0
    p = {"id": _nid(), "type": kind, "title": title, "description": desc,
         "gridPos": {"h": h, "w": w, "x": used, "y": y},
         "datasource": DS, "fieldConfig": {"defaults": defaults, "overrides": []},
         "options": opts, "targets": ts_targets}
    panels.append(p)


# Display names for the usage event ids. One label_replace per id, generated
# here so a new event id is one line rather than a hand-nested expression.
_PLAIN_EVENT_NAMES = {
    "page_view": "opened the app",
    "tab_view": "switched tab",
    "item_view": "clicked something",
    "login_ok": "logged in",
    "login_fail": "login failed",
    "sync_ok": "synced fresh data",
    "sync_fail": "sync failed",
    "sync_cached": "refreshed from cache",
    "feedback_fill_ok": "submitted feedback",
    "feedback_fill_fail": "feedback failed",
}
_PLAIN_EVENTS = "increase(onesrm_events_total{event=~\"" + "|".join(_PLAIN_EVENT_NAMES) + "\"}[1h])"
for _id, _label in _PLAIN_EVENT_NAMES.items():
    _PLAIN_EVENTS = (f'label_replace({_PLAIN_EVENTS}, "event", "{_label}", "event", "{_id}")')

# ══════════════════════════════════════════════════════════════════
# PRODUCT — ordered exactly as the product questions are asked
# ══════════════════════════════════════════════════════════════════
# Read this half top-to-bottom and it tells one story: how many people came,
# whether they stayed, what they did, how long they waited, where that wait
# went, and what broke. Infrastructure (process/HTTP/DB health) sits BELOW it,
# because it only matters once the product numbers look wrong.
#
# Duplicates were removed when this was consolidated: the same series used to
# appear in both a legacy row and a product row (active users, hourly activity,
# events by type, top tabs, per-phase sync time, DB size). One panel per
# question now; the surviving panel keeps the clearer title and description.

row("Who uses it",
    "New vs returning vs total people, and how long a visit lasts. Read left to right: "
    "how many came, did they stay, what did they touch. People appear as a short hash — never a netid.")

add("How many new people?", "First-time users: accounts whose very first activity was in the last 24h "
    "and in the last 7 days. This is the growth number — a steady zero while total stays flat "
    "means nobody new is arriving.",
    [("onesrm_users_new_24h", "in the last 24h"), ("onesrm_users_new_7d", "in the last 7 days")],
    kind="stat", w=6, h=4, stat_calc="lastNotNull")
add("How many came back in 24h?", "People who used the app in the last 24h and are NOT first-timers. New + "
    "returning = everyone active in that window, so if the two do not add up to the active "
    "number, something is misclassified.",
    [("onesrm_users_returning_24h", "returned (24h)")],
    kind="stat", w=6, h=4, stat_calc="lastNotNull")
add("How many accounts exist?", "Accounts, and how many of those have synced at least once. When they are EQUAL "
    "every account is working, which is the normal healthy state; when the synced count falls "
    "behind, those accounts signed up and never finished a first sync — the most expensive kind "
    "of dropout.",
    [("onesrm_users_total", "accounts"), ("onesrm_users_synced_total", "synced at least once")],
    kind="stat", w=6, h=4, stat_calc="lastNotNull")
add("How many are active?", "Distinct people in three windows. The sources differ on purpose: "
    "'right now' is live in-process activity, while the 24h and 7d numbers are read from the event "
    "table. Right after a deploy the live count can briefly read lower than 'active in 24h' — that is "
    "a restart artefact, not a contradiction.",
    [("count((sum by (uid) (rate(onesrm_active_users_total{uid!=\"anonymous\"}[5m]))) > 0)",
      "active right now (5 min)"),
     ("onesrm_users_active_24h", "active in the last 24h"),
     ("onesrm_users_active_7d", "active in the last 7 days")],
    kind="stat", w=6, h=4, stat_calc="lastNotNull")

add("When are people using it?", "Distinct people active in each hour of the day, over the last 7 days, "
    "in IST. Read it as a clock face: the tall bars are when a sync, a push or a deploy costs the "
    "fewest people their time. Counted from the usage log, not the live counter — the counter resets "
    "on deploy and Prometheus keeps every user series forever, so counting series reported the "
    "all-time signup count instead of who was actually around.",
    [("onesrm_activity_by_hour", "{{hour}}:00")],
    kind="barchart", w=12, h=8, instant=True)
add("What are people doing?", "Every event the app records, split by type, named in plain words "
    "rather than by the internal event id.",
    [(_PLAIN_EVENTS, "{{event}}")],
    w=12, h=8)

add("How long does a visit last?", "From someone's first click to their last, with a 30-minute idle gap "
    "ending a visit. The median is a typical sitting; the 90th percentile is the long-visit tail "
    "— people keeping the app open, which is good provided the page is not slow.",
    [("histogram_quantile(0.50, sum by (le) (rate(onesrm_user_session_span_seconds_bucket[6h])))", "typical visit (median)"),
     ("histogram_quantile(0.90, sum by (le) (rate(onesrm_user_session_span_seconds_bucket[6h])))", "long visit (90th percentile)"),
     ("histogram_quantile(0.99, sum by (le) (rate(onesrm_user_session_span_seconds_bucket[6h])))", "very long (99th)")],
    w=12, h=8, unit="s")
add("Which tabs do people open?", "Tab switches per hour, one line per tab — the legend names each "
    "tab. Tabs are a client-side switch, so this is the only evidence a tab is used at all; a tab "
    "that never appears here is dead weight in the navbar.",
    [("topk(9, sum by (target) (increase(onesrm_events_total{event=\"tab_view\"}[1h])))", "{{target}}")],
    w=12, h=8)
add("What do people click inside a tab?", "Clicks on the real controls: expanding a marks component, "
    "opening a semester, hitting refresh. A control that never fires is either undiscoverable or "
    "unwanted — both are answers, and both are worth knowing before building more like it.",
    [("topk(12, sum by (item) (increase(onesrm_item_views_total[24h])))", "{{item}}")],
    w=12, h=9)
add("Is anyone using it far more than others?", "Events per person per hour, top 8. One person far "
    "above the rest is usually a stuck client reloading, not enthusiasm.",
    [("topk(8, sum by (uid) (rate(onesrm_events_total{uid!=\"anonymous\"}[1h]) * 3600))", "{{uid}}")],
    w=12, h=8)
add("Logged-out traffic", "Events with no user attached: prefetches, bots, expired sessions. A jump "
    "here with real users flat means something is scanning the site.",
    [("sum(rate(onesrm_events_total{uid=\"anonymous\"}[1h])) * 3600", "anonymous/hour")],
    w=12, h=8)

row("How long people wait",
    "Two completely different waiting experiences live behind the word 'sync'. A first login fetches "
    "everything cold and is slow by nature; a refresh by someone already signed in should be "
    "near-instant (it is usually answered from the last sync). This row keeps them apart on purpose.")

add("How long does a first login take?", "How long a fresh login takes, end to end, including the "
    "browser-driven portal fetch, split by how it ended. Only `outcome=\"ok\"` reached a session; "
    "the failure classes are the same wait with no dashboard behind it. This is the first "
    "impression — if the 95th percentile here is above about 30s, people are giving up.",
    [("histogram_quantile(0.50, sum by (le) (rate(onesrm_operation_duration_seconds_bucket{operation=\"login\"}[6h])))",
      "median"),
     ("histogram_quantile(0.95, sum by (le) (rate(onesrm_operation_duration_seconds_bucket{operation=\"login\"}[6h])))",
      "95th percentile")],
    w=12, h=8, unit="s")
add("How long does a refresh take?", "Answered from the last sync (`outcome=\"cached\"`, milliseconds), "
    "or a real round trip. If the cache line is not the fastest, caching is not working. Background "
    "auto-refreshes are `operation=\"refresh_auto\"` and are excluded — nobody waits for them.",
    [("histogram_quantile(0.50, sum by (le, outcome) (rate(onesrm_operation_duration_seconds_bucket{operation=\"refresh\"}[6h])))",
      "{{outcome}} median")],
    w=12, h=8, unit="s")
add("How often is a refresh answered instantly?", "Refreshes by terminal outcome: `cached` cost the portal "
    "nothing, `fresh`/`partial` did the round trip, `refused` never left the app, `failed` broke. A drop in "
    "`cached` means the cache window is being missed by real traffic patterns.",
    [("sum by (outcome) (increase(onesrm_operation_total{operation=\"refresh\"}[1h]))", "{{outcome}}")],
    w=12, h=8)

row("Where the sync time goes",
    "The portal (JSP pages over HTTP) and SCOPE (one REST endpoint) are separate upstreams with separate failure "
    "modes. Keeping them apart is what makes 'the sync is slow' answerable — it is nearly always "
    "ONE of them.")

add("Which part of a sync is slow?", "Median seconds each part of a sync costs. The portal should "
    "dominate; writing to SQLite should be milliseconds. A persist line climbing means the disk is "
    "the problem, not the network.",
    [("histogram_quantile(0.50, sum by (le, phase) (rate(onesrm_sync_phase_duration_seconds_bucket[6h])))",
      "{{phase}} median")],
    w=12, h=8, unit="s")
add("Where does the wait come from?", "The same thing as a proportion: what fraction of a person's wait "
    "is the portal, SCOPE, and disk. Quote this number, not the total, when arguing about where to "
    "optimise.",
    [("sum by (phase) (rate(onesrm_sync_phase_duration_seconds_sum[6h])) "
      "/ clamp_min(sum(rate(onesrm_sync_phase_duration_seconds_sum[6h])), 0.0001)", "{{phase}}")],
    w=12, h=8, unit="percentunit")
add("Which SCOPE operation is slowest?", "Every SCOPE operation by median cost. A few ops dominate a run "
    "(personal details, subjects, hourwise attendance, credit status, exam details) while the rest are "
    "sub-second — a new name appearing high on this list is upstream drift worth reacting to.",
    [("topk(10, histogram_quantile(0.50, sum by (le, op) "
      "(rate(onesrm_scope_op_duration_seconds_bucket[6h]))))", "{{op}} median")],
    w=12, h=9, unit="s")
add("Do SCOPE operations succeed?", "ok vs error per operation. Errors clustered on ONE op is that "
    "endpoint misbehaving; errors across all of them is the session or the network.",
    [("sum by (op, outcome) (increase(onesrm_scope_op_total[6h]))", "{{op}} {{outcome}}")],
    w=12, h=9)
add("SCOPE ops per sync", "How many SCOPE ops a run touched: none (everything fresh), 1-3, or 4+. "
    "High counts mean the cached SCOPE data keeps going stale.",
    [('sum by (bucket) (increase(onesrm_sync_phase_ops_total{phase="scope"}[24h]))', "{{bucket}}")],
    w=12, h=8)

row("Storage and freshness",
    "How much room the data takes, how big one person's footprint is, and how stale the freshest data "
    "in the system is. A frozen timestamp here explains every 'nothing is updating' report before you "
    "read a log.")

add("How big is one person's data?", "The distribution of per-account storage (attendance, marks, "
    "subjects, SCOPE blobs and photo together). A synced student sits around 50-80KB today; an "
    "account far to the right is one whose SCOPE blob is bloated, and the 4MB bucket should stay empty.",
    [("onesrm_user_db_bytes_bucket", "{{le}}")],
    w=12, h=8, unit="bytes")
add("How stale is the data?", "Seconds since the freshest data in the whole system. If sync age climbs "
    "past a day while the app looks healthy, nobody is syncing — that is the difference between a "
    "quiet product and a broken one.",
    [("onesrm_last_sync_age_seconds", "since last sync"),
     ("onesrm_last_usage_event_age_seconds", "since last recorded event")],
    w=12, h=8, unit="s")
add("Is the database growing?", "WAL size, event count and account count over time. The current file "
    "size is the 'DB size' tile in the infrastructure section; this shows the TREND. Usage events "
    "are retention-managed (365d): growth faster than adoption means pruning stopped.",
    [("onesrm_db_wal_bytes", "wal"),
     ("onesrm_rows_usage_events", "usage_events rows"),
     ("onesrm_rows_users", "user rows")],
    w=12, h=8)

row("Errors people hit",
    "Who is failing and on what. Broken down by the route rule (never the raw path — a path carries a "
    "netid) and by event type, so one person's broken login can be told apart from everyone's.")

add("Who is hitting errors?", "Error events per person per hour. One name going up alone is that "
    "account's credentials; every name going up together is the portal or the network.",
    [('topk(8, sum by (uid) (rate(onesrm_events_total{event=~"login_fail|sync_fail|feedback_fill_fail"}[1h]) * 3600))',
      "{{uid}}")],
    w=12, h=8)
add("Which pages fail?", "HTTP 5xx per route rule. The route name is the rule pattern (/api/login), "
    "never the URL, so this cannot leak who hit it.",
    [('topk(8, sum by (route) (rate(onesrm_http_requests_total{status_class="5xx"}[1h]) * 3600))', "{{route}}")],
    w=12, h=8)
add("Which pages are slow?", "95th-percentile latency per route. Sync routes legitimately run seconds; "
    "a static page in this list is a real problem.",
    [("topk(8, histogram_quantile(0.95, sum by (le, route) (rate(onesrm_http_request_duration_seconds_bucket[1h]))))",
      "{{route}}")],
    w=12, h=8, unit="s")

# ══════════════════════════════════════════════════════════════════
# INFRASTRUCTURE — read this only when a product number looks wrong
# ══════════════════════════════════════════════════════════════════
# Everything below answers "is the machine healthy". It sits AFTER the product
# rows on purpose: a healthy server with nobody using it is still a failure, and the
# old layout made you scroll past six rows of internals to find that out.
# ══════════════════════════════════════════════════════════════════
# 1. Liveness — the questions you ask when something is wrong
# ══════════════════════════════════════════════════════════════════
row("Liveness", "Is the app answering, is the scheduler ticking, how big is the process.")
add("Scrape up", "1 = Prometheus reached /internal/metrics. 0 means the app is down OR the "
    "metrics token no longer matches METRICS_SECRET — check the secret file before assuming a crash.",
    [('up{job="onesrm"}', "up")], kind="stat", w=4, h=4,
    thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1}])
add("Push tick age", "Seconds since the every-minute tick last succeeded. >300s means the Hermes "
    "cron job is dead, disabled, or the host is gone.",
    # guarded: the gauge is 0 until the very first tick, and time()-0 renders
    # as ~56 YEARS of "age" on a fresh deploy (observed live). The `and`
    # yields no series at all when the tick has never run, so the tile shows
    # "No data" instead of a nonsense number.
    [("(time() - onesrm_push_tick_last_success_timestamp_seconds) "
      "and (onesrm_push_tick_last_success_timestamp_seconds > 0)", "age")],
    kind="stat", w=4, h=4, unit="s",
    thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 120},
                {"color": "red", "value": 300}])
add("Portal cooldown", "Seconds the portal budget is still locked out. Non-zero means syncs are being "
    "refused for everyone right now.", [("onesrm_portal_cooldown_seconds", "cooldown")],
    kind="stat", w=4, h=4, unit="s",
    thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}])
add("Process RSS", "Resident memory. A number that only climbs across days is a leak; the container "
    "limit is the ceiling to watch.",
    [("onesrm_process_rss_bytes", "rss")], kind="stat", w=4, h=4,
    unit="bytes", thresholds=[{"color": "green", "value": None},
                              {"color": "orange", "value": 400 * 1024 * 1024}])
add("Threads", "Gunicorn runs --threads 8; a number pinned at the ceiling means requests are queuing.",
    [("onesrm_process_threads", "threads")], kind="stat", w=4, h=4)
add("DB size", "srm.db on disk. Growth is fine, a step change means a retention path stopped pruning.",
    [("onesrm_db_size_bytes", "db")], kind="stat", w=4, h=4, unit="bytes")

# ══════════════════════════════════════════════════════════════════
# 2. HTTP — every request the app serves
# ══════════════════════════════════════════════════════════════════
row("HTTP requests", "Every request, by matched route. This is the view that answers "
    "\"what is the app actually being asked to do\".")
add("Requests per minute by status class",
    "Throughput split by 2xx/3xx/4xx/5xx. A 5xx bump here is the fastest signal that a deploy broke something.",
    [('sum by (status_class) (rate(onesrm_http_requests_total[5m]) * 60)', "{{status_class}}")],
    w=12, h=8, stack=True)
add("Latency p50 / p95 / p99 across all routes",
    "Server-side request duration. The sync-bearing routes (/api/refresh, /api/login) legitimately run "
    "seconds; a jump on a static route is the interesting case.",
    [
        ('histogram_quantile(0.50, sum by (le) (rate(onesrm_http_request_duration_seconds_bucket[1h])))', "p50"),
        ('histogram_quantile(0.95, sum by (le) (rate(onesrm_http_request_duration_seconds_bucket[1h])))', "p95"),
        ('histogram_quantile(0.99, sum by (le) (rate(onesrm_http_request_duration_seconds_bucket[1h])))', "p99"),
    ], w=12, h=8, unit="s")
add("Top routes by request rate",
    "Which routes carry the traffic. Cardinality is bounded by the route table, so this cannot explode.",
    [('topk(10, sum by (route) (rate(onesrm_http_requests_total{route!="<unmatched>"}[5m]) * 60))', "{{route}}")],
    w=12, h=9)
add("Top routes by p95 latency",
    "The slowest routes over the window. Expect the sync paths here; anything else is a regression.",
    [('topk(10, histogram_quantile(0.95, sum by (le, route) (rate(onesrm_http_request_duration_seconds_bucket[1h]))))', "{{route}}")],
    w=12, h=9, unit="s")
add("Errors by route (5xx only)",
    "Only 5xx. 4xx is dominated by bad logins and bot 404s and would drown the signal.",
    [('topk(10, sum by (route) (rate(onesrm_http_requests_total{status_class="5xx"}[1h]) * 3600))', "{{route}}")],
    w=12, h=8)
add("Unmatched requests (24h)",
    "Requests for paths no route handles — scanners, stale bookmarks, or a frontend calling a removed API. "
    "A sudden jump usually means a deploy removed a route that clients still call.",
    [('sum(increase(onesrm_http_requests_total{route="<unmatched>"}[24h]))', "unmatched")],
    w=12, h=8, kind="stat")

# ══════════════════════════════════════════════════════════════════
# 3. Portal sync — the core business flow
# ══════════════════════════════════════════════════════════════════
row("Portal syncs", "The scrape pipeline: outcomes, error taxonomy, duration, and the "
    "drift signals that mean the portal changed its markup.")
add("Syncs per minute by pipeline and outcome",
    "ok vs error per pipeline (http / playwright). Playwright is archived behind a flag, so it should be flat zero.",
    [('sum by (pipeline, result) (rate(onesrm_sync_total[5m]) * 60)', "{{pipeline}}/{{result}}")],
    w=12, h=8, stack=True)
add("Error classes (1h)",
    "The typed error vocabulary: bad_credentials, rate_limited, portal_cooldown, busy, portal_down, "
    "markup_changed, internal, auth, captcha, other. One class dominating names the cause.",
    [('sum by (error) (increase(onesrm_sync_total{result="error"}[1h]))', "{{error}}")],
    w=12, h=8)
add("Sync duration p50 / p95",
    "End-to-end sync time. The pipeline deadline is 150s; p95 approaching it means users are timing out.",
    [
        ('histogram_quantile(0.50, sum by (le) (rate(onesrm_sync_duration_seconds_bucket[1h])))', "p50"),
        ('histogram_quantile(0.95, sum by (le) (rate(onesrm_sync_duration_seconds_bucket[1h])))', "p95"),
    ], w=12, h=8, unit="s")
add("Cache hits vs joined vs real syncs (1h)",
    "How much work single-flight and caching is saving. cached/joined should dwarf real syncs; if they do not, "
    "every user is paying full scrape cost.",
    [("sum(increase(onesrm_sync_cached_total[1h]))", "cached"),
     ("sum(increase(onesrm_sync_joined_total[1h]))", "joined"),
     ('sum(increase(onesrm_sync_total{result="ok"}[1h]))', "real")], w=12, h=8)
add("Parse-empty by page (24h) — portal drift",
    "A page parsed to zero records. Alive-empty is legitimate for seasonal pages (exams outside their "
    "window); a page that is normally populated going empty is the earliest markup-drift signal.",
    [('sum by (page) (increase(onesrm_parse_empty_total[24h]))', "{{page}}")], w=12, h=8)
add("Scrape-lock rejections",
    "A second scrape for the same user while one is in flight. Sustained rejections mean users are "
    "double-tapping refresh or a client is retrying too aggressively.",
    [('sum by (op) (rate(onesrm_scrape_lock_rejections_total[1h]) * 60)', "{{op}}")], w=12, h=8)
add("Captcha attempts per login",
    "Average OCR attempts to clear the login captcha. A rising average means the captcha images are "
    "getting harder or the OCR model is degrading.",
    [("rate(onesrm_captcha_attempts_per_login_sum[1h]) / clamp_min(rate(onesrm_captcha_attempts_per_login_count[1h]), 0.0005)", "avg attempts")],
    w=12, h=8)
add("Preflight fates (1h)",
    "The captcha pre-warm pipeline: ready / consumed / wasted / busy / failed. A high 'wasted' share means "
    "we are pre-warming sessions nobody uses; 'failed' means the pre-warm is not landing.",
    [("sum by (outcome) (increase(onesrm_preflight_total[1h]))", "{{outcome}}")], w=12, h=8)

# ══════════════════════════════════════════════════════════════════
# 4. SCOPE backend — the second data source
# ══════════════════════════════════════════════════════════════════
row("SCOPE backend", "The SRMIST-SCOPE mobile API: per-operation call rate, outcomes and latency. "
    "Faults here never affect the portal pipeline, but they surface as empty tabs.")
add("Calls per minute by operation",
    "Which SCOPE ops drive traffic. A single op jumping is usually a page retry loop.",
    [('sum by (op) (rate(onesrm_scope_calls_total[5m]) * 60)', "{{op}}")], w=12, h=8)
add("Outcome split (1h)",
    "ok / http_error / transport_error. transport_error means the SCOPE host was unreachable or timed out; "
    "http_error means it answered with a fault.",
    [('sum by (outcome) (increase(onesrm_scope_calls_total[1h]))', "{{outcome}}")], w=12, h=8)
add("Latency p50 / p95 by operation",
    "SCOPE round-trip time. The client timeout is 30s; anything near it is about to start failing.",
    [
        ('histogram_quantile(0.50, sum by (le, op) (rate(onesrm_scope_call_duration_seconds_bucket[1h])))', "p50 {{op}}"),
        ('histogram_quantile(0.95, sum by (le, op) (rate(onesrm_scope_call_duration_seconds_bucket[1h])))', "p95 {{op}}"),
    ], w=12, h=9, unit="s")
add("Fault rate by operation",
    "Share of calls that were not ok. A single op at a high fault rate points at a contract change on that op.",
    [('sum by (op) (rate(onesrm_scope_calls_total{outcome!="ok"}[1h])) / clamp_min(sum by (op) (rate(onesrm_scope_calls_total[1h])), 0.0001)', "{{op}}")],
    w=12, h=9, unit="percentunit")

# ══════════════════════════════════════════════════════════════════
# 5. Push notifications
# ══════════════════════════════════════════════════════════════════
row("Push notifications", "Delivery attempts against the browser push services. Dead subscriptions "
    "accumulate here before any user complains.")
add("Delivery outcomes (1h)",
    "ok / retryable / dead / deadline / error. 'dead' is a 404/410 — the subscription is gone and gets "
    "deleted. 'deadline' means the tick ran out of time and deferred the send.",
    [("sum by (outcome) (increase(onesrm_push_send_total[1h]))", "{{outcome}}")], w=12, h=8)
add("Send latency p50 / p95",
    "Time inside pywebpush. The per-send timeout is 5s, so p95 near 5 means the push services are hanging.",
    [
        ('histogram_quantile(0.50, sum by (le) (rate(onesrm_push_send_duration_seconds_bucket[1h])))', "p50"),
        ('histogram_quantile(0.95, sum by (le) (rate(onesrm_push_send_duration_seconds_bucket[1h])))', "p95"),
    ], w=12, h=8, unit="s")
add("Delivery success rate",
    "ok / all attempts. A drop here with a flat request rate means the push services changed behaviour.",
    [('sum(rate(onesrm_push_send_total{outcome="ok"}[1h])) / clamp_min(sum(rate(onesrm_push_send_total[1h])), 0.0001)', "success rate")],
    w=12, h=8, unit="percentunit")
add("Push tick throughput (1h)",
    "Ticks that completed ok vs errored. One per minute is expected; a gap shows up as fewer 'ok' bars.",
    [('sum by (outcome) (increase(onesrm_push_tick_total[1h]))', "{{outcome}}")], w=12, h=8)

# ══════════════════════════════════════════════════════════════════
# 6. Database and data growth
# ══════════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════════
# 6. Users and usage — who comes, when, and what they read
# ══════════════════════════════════════════════════════════════════

dashboard = {
    "uid": "onesrm-observability",
    "title": "OneSRM",
    "description": "Everything OneSRM measures, grouped by subsystem. Panels are generated from "
                   "scripts/build_dashboard.py — edit that file, not this JSON.",
    "tags": ["onesrm", "observability"],
    "timezone": "browser",
    "schemaVersion": 39,
    "version": 2,
    "editable": False,
    "graphTooltip": 1,
    "time": {"from": "now-6h", "to": "now"},
    "refresh": "30s",
    "panels": panels,
    "links": [],
}

text = json.dumps(dashboard, indent=2, sort_keys=False) + "\n"
if "--check" in sys.argv:
    current = OUT.read_text() if OUT.exists() else ""
    if current != text:
        print(f"STALE: {OUT} does not match scripts/build_dashboard.py")
        sys.exit(1)
    print("dashboard JSON is current")
    sys.exit(0)

OUT.write_text(text)
print(f"wrote {OUT} — {len(panels)} panels, {sum(1 for p in panels if p['type']=='row')} rows")
