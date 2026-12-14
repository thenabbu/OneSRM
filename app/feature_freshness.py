"""What each feature actually served, and how a journey ended.

One vocabulary, recorded at the point where the decision is made - never
inferred later from logs:

  * a refresh commits portal data       app/routes_sync.persist_sync
  * a view picks portal or SCOPE        app/views/dashboard, app/views/timetable,
                                        app/views/fees
  * a SCOPE run finishes                app/scope/sync.scope_cold_sync
  * a refresh journey ends              app/routes_sync._refresh_core

A feature's freshness is derived from the clock the durable payload carries:
users.feature_clocks_json[<column>] for the portal columns (advanced only when
that payload was written from fresh portal data, so a sync that KEPT stored
marks cannot stamp them), users.scope_json[<op>].ts for a SCOPE payload, and
timetable_groups.tt_fetched_at for the official grid. A record with no clock
stays `unknown`; it is never backfilled from a guess.

The refresh JOURNEY is recorded here too, once per accepted attempt at its
terminal boundary: whether the sync was cache, failed, or committed something
while keeping something else. That is the same question as the served labels -
did this refresh actually bring new data - so it lives in one place with them
and no other series records a refresh outcome.

Every label value is checked against a closed set here, so a typo at a call
site cannot mint a new series.
"""
import time

from . import metrics

FEATURES = ("attendance", "marks", "timetable", "fees")
FRESHNESS = ("fresh", "stale", "missing", "valid_empty", "unknown")
SOURCES = ("portal", "scope")
REFRESH_OUTCOMES = ("fresh", "cached", "partial", "refused", "failed")
FEATURE_GROUPS = ("portal", "scope")
SCOPE_RESULTS = ("committed", "partial", "auth", "transport", "decode",
                 "cache", "disabled", "aborted")

# How long each feature's data stays fresh. Mirrors app.scope.sync.ttl_for()
# for the ops that back the feature; tests/unit/test_feature_freshness.py
# asserts they still agree, because a silent drift here would label a
# 30-minute attendance row fresh for a day.
ATTENDANCE_TTL_S = 1800
MARKS_TTL_S = 1800
TIMETABLE_TTL_S = 24 * 3600
FEES_TTL_S = 1800


def label(ts, ttl, now=None, valid_empty=False):
    """Freshness of one timestamped record, AGE FIRST.

    `valid_empty` marks a recognized-empty answer (a zero-dues page), which is
    real data rather than absent data - but only while it is young. An empty
    answer aging past its TTL is `stale`: reporting it as valid_empty forever
    is exactly the "an old empty response looks current" bug. No clock at all
    is `unknown`, empty or not.
    """
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts <= 0:
        return "unknown"
    now = time.time() if now is None else now
    if now - ts >= ttl:
        return "stale"
    return "valid_empty" if valid_empty else "fresh"


def clock(clocks, column):
    """Epoch the payload in `column` last materialized from fresh portal data,
    0 when that row predates the clock (older rows carry '{}')."""
    entry = clocks.get(column) if isinstance(clocks, dict) else None
    try:
        return int(entry or 0)
    except (TypeError, ValueError):
        return 0


def op_ts(blob, ops):
    """Oldest timestamp among the stored ops a feature needs, 0 when any is
    missing. Oldest, not newest: a feature is only as fresh as its weakest op."""
    blob = blob if isinstance(blob, dict) else {}
    stamps = []
    for op in ops:
        entry = blob.get(op)
        ts = entry.get("ts") if isinstance(entry, dict) else None
        try:
            ts = int(ts or 0)
        except (TypeError, ValueError):
            ts = 0
        if ts <= 0:
            return 0
        stamps.append(ts)
    return min(stamps) if stamps else 0


def record(feature, freshness, source="portal"):
    """One served-feature observation. Out-of-vocabulary input is dropped."""
    if feature not in FEATURES or freshness not in FRESHNESS or source not in SOURCES:
        return
    metrics.inc("onesrm_feature_responses_total", feature=feature, freshness=freshness)
    metrics.inc("onesrm_fallback_served_total", feature=feature, source=source)


def refresh(feature_group, outcome):
    """One terminal observation per accepted refresh attempt."""
    if feature_group in FEATURE_GROUPS and outcome in REFRESH_OUTCOMES:
        metrics.inc("onesrm_refresh_total", feature_group=feature_group,
                    outcome=outcome)


def scope_result(result):
    """How one SCOPE run ended. `ok` is not a value on purpose: a run's
    success is `committed` (the blob write landed), because fetched-but-not-
    stored is exactly the false success this family exists to kill."""
    if result in SCOPE_RESULTS:
        metrics.inc("onesrm_scope_result_total", result=result)


def scope_breakup_result(result):
    """The mark-breakup pass has its own outcome: the primary marks payload
    can be fine while method 45 fails, and one must not stamp the other."""
    if result in SCOPE_RESULTS:
        metrics.inc("onesrm_scope_breakup_result_total", result=result)
