"""SCOPE cold sync — session handling + paced op fetch into users.scope_json.

Import surface (stable for later PRs): app.scope.sync.ensure_scope_session /
app.scope.sync.scope_cold_sync. Everything imported here lives in
app.scope.* or app.db — nothing touches app.app (same no-circular-import
rule http_scraper follows; app.app will import THIS module lazily when the
cold-sync hook lands in the UI PRs).

Discipline (mission contract):
  preserve-if-empty — a failing op NEVER deletes its stored scope_json key
  (log + skip); an alive-empty answer ({Status, Data:""}) IS data, stored
  as-is. ScopeAuthError -> ONE relogin + retry of THAT op, never a loop.
  ScopeTransportError -> break the run, keep what landed, one ERROR line.
"""
import json
import logging
import queue
import threading
import time

from app.db import save_scope_session, user_scope, user_scope_data, write_scope_data
from app.scope.client import ScopeAuthError, ScopeError, ScopeTransportError, data_op, login
from app.scope.ops import enabled_features, ops_for

log = logging.getLogger("onesrm.scope")

PACE_S = 0.0  # no inter-op sleep: the backend self-paces (~25 req/s ceiling measured);
#              the old 0.5s cost 6.5s per 14-op pass and bought nothing. Kept as a
#              knob so ops can dial it up during an upstream incident.

# Fetched by a bounded pool instead of one-at-a-time. Measured live 2026-10-29:
# five ops cost 5.6-13s EVERY run (getPersonalDetails, getProgramSubCategoryWise
# Subjects, getHourwiseAttendance, getSubCategorySemesterWiseStatus, getExamDetails)
# while the other 17 cost 120-650ms. Sequential + pace on the shipped 14-op
# DEFAULT_FEATURES measured 108.0s; this pool measured 31.0s on the same set
# (3.49x) with byte-identical payloads. Size 8 is the measured optimum — past 8
# the server contends and wall time gets WORSE, so do not raise it.
SCOPE_POOL = 8
# Total upstream slots are the scarce resource, so cap concurrency across ALL
# netids in this process: N simultaneous syncs must not multiply into N*8 sockets.
_slots = threading.BoundedSemaphore(SCOPE_POOL)


# ── Hot/cold split (same model as the portal pipeline) ───────────────────
# README 'Hot/cold data' + http_scraper.fetch(cold=...): hot data is refreshed
# on every sync, cold data is reused until stale. One blanket TTL is wrong for
# SCOPE because its ops change at wildly different rates — attendance moves
# daily, a transcript moves a few times a semester — and each cold op still
# costs 5.6-13s of upstream time to re-fetch.
#
# HOT  = changes daily, and is what a student opens the app to see.
# COLD = settled once published; re-fetching it burns the backend's slots for
#        data that cannot have moved.
# Anything not named in a class falls back to SCOPE_TTL_S (never fetched stale).
HOT_OPS = frozenset({
    "getPersonalDetails",              # advisor/section/hostel can change mid-term
    "getCummulativeAttendance",        # moves every teaching day
    "getSubjectwiseAttendance",        # moves every teaching day
    "getHourwiseAttendance",           # moves every teaching day
    "getInternalMarkDetails",          # internal assessment is entered through the term
    "getFeeDetails",                   # dues change on payment
    "getFinanceDetails",               # ledger grows on payment
    "getViewNotificationListJson",     # an inbox
})

COLD_OPS = frozenset({
    "getExamDetails",                          # settled after result publication
    "getProgramSubCategoryWiseSubjects",       # transcript; changes on completion
    "getSubCategoryWiseStatus",                # credit totals, settle per semester
    "getSubCategorySemesterWiseStatus",
    "getStudentExamProvisionalResult",         # season payload, settles at the end
    "getStudentExamRevaluationResult",
    "getSubjects",                             # course registration, settles early
    # Unpublished by the service on 2026-11-30 (live WSDL has 45 ops and
    # getFeeDetails is the only fee call left). Cold so a resurrection or a
    # removal costs one probe a day, not one per page visit.
    "getStudentExamFeesDetails",
    "getStudentTuitionFeesDetails",
})

SCOPE_TTL_S = 1800          # hot: 30 min, matches the app's sync cadence
SCOPE_COLD_TTL_S = 24 * 3600  # cold: 24h, same number the portal pipeline uses

# Fallback-only ops: they back a portal-owned page, so they are useless on a
# 30-minute cadence but must already be stored when the portal scrape fails.
COLD_FALLBACK_OPS = frozenset({"getTimetableGrid", "getTimetableLegend"})
# Dependent pass (method 45, one subjectid per subject) — not an op name that
# ops_for() can emit, so it has its own storage key and TTL.
BREAKUP_KEY = "getMarksBreakup"
BREAKUP_TTL_S = SCOPE_COLD_TTL_S

# Ops a student actually sees on first paint. Fetched FIRST so the dashboard
# is complete while the long tail (academics/fees/placement) is still landing.
# This is ordering only — every enabled op is still fetched, so no feature
# disappears and SCOPE_FEATURES keeps deciding visibility.
FIRST_PAINT_OPS = (
    "getPersonalDetails",          # profile card + navbar name
    "getCummulativeAttendance",    # overall attendance strip
    "getSubjectwiseAttendance",    # per-subject risk bars
    "getInternalMarkDetails",      # marks preview
    "getHourwiseAttendance",       # day/hour grid
)


def ttl_for(op):
    """Per-op freshness window: hot 30min, cold 24h, unknown 30min."""
    if op in COLD_OPS or op in COLD_FALLBACK_OPS:
        return SCOPE_COLD_TTL_S
    return SCOPE_TTL_S

# ponytail: one in-process lock per netid — ceiling = sync throughput per
# account inside one process; upgrade path = per-account file locks if this
# ever runs multi-worker.
_locks: dict = {}
_locks_guard = threading.Lock()


def _lock_for(netid):
    with _locks_guard:
        if netid not in _locks:
            _locks[netid] = threading.Lock()
        return _locks[netid]


def _login_and_persist(netid, password):
    res = login(netid, password)
    save_scope_session(netid, res["sid"], res["studentid"])
    return {"sid": res["sid"], "studentid": res["studentid"]}


def ensure_scope_session(netid, password):
    """The stored scope_sid if the row has one, else a fresh login
    (persisted before returning)."""
    row = user_scope(netid)
    if row and row["scope_sid"]:
        return {"sid": row["scope_sid"], "studentid": row["scope_studentid"]}
    return _login_and_persist(netid, password)


def _stored(netid):
    row = user_scope_data(netid)
    try:
        stored = json.loads(row["scope_json"]) if row and row["scope_json"] else {}
    except ValueError:
        stored = {}
    return stored if isinstance(stored, dict) else {}


def _pending_ops(stored, ops, now, force=False):
    """The ops that actually need a fetch: missing, or older than their class TTL.

    Fresh ops are kept as-is — each op is an upstream call costing 120ms to 13s,
    so re-fetching a fresh one is pure waste (and burns the backend's slots).
    Hot/cold split: attendance/marks/profile go stale in 30 min; a transcript or
    a published result effectively never moves inside a day.
    """
    if force:
        return list(ops)
    out = []
    for op in ops:
        e = stored.get(op) if isinstance(stored, dict) else None
        ts = e.get("ts") if isinstance(e, dict) else None
        if isinstance(ts, (int, float)) and ts and (now - int(ts)) < ttl_for(op):
            continue
        # A permanent op failure is stamped so a method the service no longer
        # publishes backs off on its TTL instead of being retried on every
        # page visit (that retry loop was the 2026-11-30 staging incident).
        err_ts = e.get("err_ts") if isinstance(e, dict) else None
        if isinstance(err_ts, (int, float)) and err_ts and (now - int(err_ts)) < ttl_for(op):
            continue
        out.append(op)
    return out


def scope_needs_sync(netid, force=False):
    """True when any enabled op is missing or stale. One users-row read.

    The dashboard uses this as its cheap "is a sync due?" check — it must not
    log in, fetch, or touch the network.
    """
    ops = ops_for(enabled_features())
    if not ops:
        return False
    return bool(_pending_ops(_stored(netid), ops, int(time.time()), force))


def _fetch_pending(pending, sid):
    """Fetch `pending` with a bounded worker pool. Returns {op: (kind, value)}.

    kind is "ok" | "err" | "transport" | "auth"; the caller keeps the existing
    per-kind policy (preserve-if-empty, abort-on-transport, one relogin on auth).
    One connection per op by design — the five expensive ops close the socket
    after replying, so a shared socket loses everything queued behind them
    (measured: 1 of 22 ops survived such a pipeline).

    A transport fault sets `stop`, so workers stop pulling NEW ops from the
    queue: a dead upstream must not cost the remaining fetches. Ops already
    in flight still complete (they were dispatched before the fault, and
    cancelling a live SCOPE call buys nothing) — that is the ceiling of this
    design, and why the caller decides storage per op rather than assuming
    nothing landed.
    """
    out: dict = {}
    guard = threading.Lock()
    stop = threading.Event()
    q = queue.Queue()
    for op in pending:
        q.put(op)

    def worker():
        while not stop.is_set():
            try:
                op = q.get_nowait()
            except queue.Empty:
                return
            with _slots:
                t_op = time.monotonic()
                try:
                    data = data_op(op, sid)
                except ScopeAuthError as e:
                    kind, val = "auth", e
                except ScopeTransportError as e:
                    kind, val = "transport", e
                    stop.set()          # dead upstream: don't dispatch the rest
                except ScopeError as e:
                    kind, val = "err", e
                else:
                    kind, val = "ok", data
                finally:
                    # Per-op cost, measured where the socket actually is. The
                    # phase span says "SCOPE took 27s" for a whole run; this
                    # says WHICH op owns those seconds, which is the only form
                    # actionable against a slow upstream. `op` is an op name
                    # from the fixed ops registry (never user input), so the
                    # label vocabulary is closed by construction.
                    try:
                        from .. import metrics
                        metrics.observe("onesrm_scope_op_duration_seconds",
                                        time.monotonic() - t_op, op=op)
                        metrics.inc("onesrm_scope_op_total", op=op, outcome=kind)
                    except Exception:
                        pass
            with guard:
                out[op] = (kind, val)

    n = min(SCOPE_POOL, len(pending))
    ths = [threading.Thread(target=worker, daemon=True) for _ in range(n)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return out


def _data_rows(payload):
    """Data list from a SCOPE envelope, else the payload itself when a list."""
    if isinstance(payload, dict):
        data = payload.get("Data")
        return data if isinstance(data, list) else []
    return payload if isinstance(payload, list) else []


def _fallback_due(stored, key, now, force):
    entry = stored.get(key) if isinstance(stored, dict) else None
    ts = entry.get("ts") if isinstance(entry, dict) else None
    return force or not (isinstance(ts, (int, float)) and ts
                         and now - int(ts) < BREAKUP_TTL_S)


def _fetch_breakups(sid, marks_payload):
    """{subjectid: envelope} from method 45, one call per subject in the marks rows.

    Dependent: 45 requires a subjectid, so it cannot ride the flat op list. A
    fault propagates so the caller keeps the previous blob instead of storing a
    half answer — a missing backup must not cost the primary ops that landed.
    """
    out = {}
    for row in _data_rows(marks_payload):
        subject_id = str(row.get("subjectid") or "")
        if subject_id:
            out[subject_id] = data_op("getInternalMarkBreakupDetails", sid,
                                      {"subjectid": subject_id})
    return out


def scope_cold_sync(netid, password, force=False):
    """Fetch the MISSING/STALE enabled ops into users.scope_json[<op>] =
    {"data": <parsed response>, "ts": <epoch>}; scope_fetched_at stamped at
    the end ONLY when the run completed (an aborted run is not fresh).
    Returns {"ok", "skipped", "fresh", "ops", "aborted"} for callers/tests.

    Incremental by design: fresh ops are never re-fetched, a per-op failure
    keeps that op's stored payload+ts, and a transport fault aborts the run
    with what landed preserved. Ops are fetched concurrently (see SCOPE_POOL);
    the ordering of `pending` no longer determines wall time.
    """
    t_scope = time.monotonic()
    with _lock_for(netid):
        ops = ops_for(enabled_features())
        if not ops:
            _record_scope_result("disabled")
            return {"ok": 0, "skipped": 0, "fresh": 0, "ops": 0, "aborted": False}
        stored = _stored(netid)
        pending = _pending_ops(stored, ops, int(time.time()), force)
        if not pending:
            log.info("scope.sync netid=%s nothing stale (%d op(s) fresh)", netid, len(ops))
            _record_sync_phase("scope", time.monotonic() - t_scope, 0)
            _record_scope_result("cache")
            return {"ok": 0, "skipped": 0, "fresh": len(ops), "ops": len(ops), "aborted": False}
        try:
            session = ensure_scope_session(netid, password)
        except ScopeAuthError:
            _record_scope_result("auth")
            raise
        except ScopeTransportError:
            _record_scope_result("transport")
            raise
        except ScopeError:
            _record_scope_result("decode")
            raise
        ok = skipped = 0
        aborted = False
        # Dashboard-first ordering: first-paint ops claim the pool slots first,
        # so a student's top-level cards land before the long tail. Pure
        # ordering — the full enabled set is still fetched in this same run.
        pending_ordered = sorted(pending,
                                 key=lambda o: (o not in FIRST_PAINT_OPS, pending.index(o)))
        results = _fetch_pending(pending_ordered, session["sid"])
        # Store every payload that landed BEFORE the abort policy runs. The
        # pool has already finished, so an abort decision must never discard a
        # good answer: one transport fault used to throw away 16 fetched ops
        # (logs said ok=0 while 17 were dispatched).
        for op in pending:
            if results.get(op, (None,))[0] == "ok":
                stored[op] = {"data": results[op][1], "ts": int(time.time())}
                ok += 1
        # Deterministic order so logs and tests don't depend on thread scheduling.
        for op in pending:
            kind, val = results.get(op, ("err", ScopeError("op never fetched")))
            if kind == "ok":
                continue
            elif kind == "auth":
                # credential fault: ONE relogin + retry of THIS op, never a loop
                try:
                    session = _login_and_persist(netid, password)
                    stored[op] = {"data": data_op(op, session["sid"]), "ts": int(time.time())}
                    ok += 1
                except ScopeTransportError as e:
                    log.error("scope.sync op=%s transport fault after relogin: %s — aborting run", op, e)
                    aborted = True
                    break
                except ScopeError as e:
                    log.warning("scope.sync op=%s still failing after one relogin, skipped (stored key preserved): %s", op, e)
                    skipped += 1
                    continue
            elif kind == "transport":
                log.error("scope.sync op=%s transport fault: %s — aborting run, %d stored op(s) kept", op, val, len(stored))
                aborted = True
                break
            else:
                # Permanent op fault (e.g. a method the service stopped
                # publishing): stamp err_ts so the op backs off on its TTL
                # instead of being retried on every page visit, and keep any
                # payload already stored (preserve-if-empty).
                prev_e = stored.get(op) if isinstance(stored.get(op), dict) else {}
                stored[op] = {**prev_e, "err": str(val)[:200], "err_ts": int(time.time())}
                log.warning("scope.sync op=%s failed, backing off %ds (stored key preserved): %s",
                            op, ttl_for(op), val)
                skipped += 1
                continue
        # Dependent fallback pass for /marks: the component breakdown (method 45)
        # needs a subjectid per subject, so it cannot ride the flat op list.
        # Runs only when marks is enabled and a marks payload is stored, at most
        # once a day, and never on an aborted run (the sid may already be dead).
        now = int(time.time())
        breakup_due = (not aborted and "marks" in enabled_features()
                       and _fallback_due(stored, BREAKUP_KEY, now, force)
                       and bool((stored.get("getInternalMarkDetails") or {}).get("data")
                                if isinstance(stored.get("getInternalMarkDetails"), dict) else None))
        breakup_ok = False
        if breakup_due:
            marks_payload = stored["getInternalMarkDetails"]["data"]
            try:
                rows = _fetch_breakups(session["sid"], marks_payload)
            except ScopeAuthError:
                _record_breakup_result("auth")
                log.warning("scope.sync breakup fallback failed, keeping stored blob: auth")
            except ScopeTransportError:
                _record_breakup_result("transport")
                log.warning("scope.sync breakup fallback failed, keeping stored blob: transport")
            except ScopeError as e:
                _record_breakup_result("decode")
                log.warning("scope.sync breakup fallback failed, keeping stored blob: %s", e)
            else:
                stored[BREAKUP_KEY] = {"data": rows, "ts": now}
                breakup_ok = True
        # an aborted run must NOT claim freshness — keep whatever stamp the row
        # already had. (user_scope_data SELECTs scope_fetched_at, not the row.)
        prev = user_scope_data(netid)
        prev_at = (prev["scope_fetched_at"] or 0) if prev else 0
        stamp = prev_at if aborted else int(time.time())
        write_scope_data(netid, json.dumps(stored, ensure_ascii=False), stamp)
        log.info("scope.sync netid=%s pending=%d ok=%d skipped=%d aborted=%s stored=%d",
                 netid, len(pending), ok, skipped, aborted, len(stored))
        _record_sync_phase("scope", time.monotonic() - t_scope, len(pending))
        # One terminal result for the RUN, at the boundary where the blob write
        # happened: an aborted run is never a success, a run with nothing landed
        # is not `committed` either, and the breakup pass reports separately.
        if aborted:
            _record_scope_result("aborted")
        elif ok == 0:
            # the write happened, but nothing new landed: not a success
            _record_scope_result("partial")
        elif skipped or (breakup_due and not breakup_ok):
            _record_scope_result("partial")
        else:
            _record_scope_result("committed")
        return {"ok": ok, "skipped": skipped, "fresh": len(ops) - len(pending),
                "ops": len(ops), "aborted": aborted}


def _record_scope_result(result):
    """Terminal result of one SCOPE run (see feature_freshness.SCOPE_RESULTS)."""
    try:
        from .. import feature_freshness
        feature_freshness.scope_result(result)
    except Exception:
        pass


def _record_breakup_result(result):
    """Terminal result of the mark-breakup pass, kept apart from the run."""
    try:
        from .. import feature_freshness
        feature_freshness.scope_breakup_result(result)
    except Exception:
        pass


def _record_sync_phase(phase, seconds, ops):
    """One sync span into metrics, split by data source.

    The dashboard's whole point here is proportionality: "the sync takes 40s"
    is useless, "31s of it is the portal and 2s is SCOPE" is actionable. Phase
    is a literal ('portal' | 'scope' | 'persist'), so cardinality is three.
    """
    try:
        from .. import metrics
        metrics.observe("onesrm_sync_phase_duration_seconds", seconds, phase=phase)
        metrics.inc("onesrm_sync_phase_ops_total", phase=phase,
                    bucket="0" if ops == 0 else "1-3" if ops <= 3 else "4+")
    except Exception:
        pass
