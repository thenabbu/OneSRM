"""What each feature actually served, and how a journey ended.

One vocabulary, recorded at the point where the decision is made - never
inferred later from logs:

  * a refresh commits portal data       app/routes_sync.persist_sync
  * a view picks portal or SCOPE        app/views/dashboard, app/views/timetable,
                                        app/views/fees
  * a SCOPE run finishes                app/scope/sync.scope_cold_sync
  * a refresh journey ends              app/routes_sync._refresh_core

No new persisted state. A feature's freshness is derived from the timestamp the
durable payload already carries (users.scope_json[<op>].ts, users.last_fetch,
timetable_groups.tt_fetched_at), so a label cannot advance unless that payload
advanced. A record with no timestamp stays `unknown`; it is never backfilled
from a guess.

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
    """Freshness of one timestamped record: `fresh`, `stale`, `valid_empty`
    or `unknown` when the record carries no timestamp at all."""
    if valid_empty:
        return "valid_empty"
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts <= 0:
        return "unknown"
    now = time.time() if now is None else now
    return "fresh" if now - ts < ttl else "stale"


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


def preserved(res):
    """The fetch keys that came back empty/absent, i.e. kept from stored data.

    The same contract _merge_fetch_result applies (an absent/empty fetch key
    never clobbers stored data), read from the fetch result alone so a journey
    can label itself partial without a second row read. Only keys that were
    actually part of this fetch count: a hot sync that never requests the cold
    pages is not "preserving" them, it never asked.
    """
    return [key for key in ("data", "marks", "subjects", "exams", "faculty",
                            "portal_fees")
            if key in res and not res.get(key)]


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
