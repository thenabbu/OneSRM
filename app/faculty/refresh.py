"""Keep the shared mirror current: the list every week, details in slices.

One sweep serves every account, so this is the cheapest data in the app: one
HTTP request a week for the whole directory. Detail pages are the expensive
half (253 of them at 1 req/s) and are spent 40 at a time, oldest first, so the
whole directory converges over a few days without any single run being long
enough to matter.

Never on a request path: a page load may KICK a stale refresh, then renders the
data it already has.
"""
import argparse
import json
import logging
import threading
import time

from .. import metrics
from ..db import connect, db, transaction
from . import contract, fetch, merge, search, store

log = logging.getLogger("onesrm.faculty")

LIST_TTL_S = 7 * 86400          # the directory moves a few times a term
DETAIL_TTL_S = 30 * 86400       # a profile is a CV, not a feed
DETAIL_BUDGET = 40              # per run; ~40 s at the module's 1 req/s
# A cold mirror has almost no phone numbers: srmup dropped `contact` from the
# list in Oct 2026, so only a detail page carries one. 40 a week would take six
# weeks to cover the directory, and "Your teachers" shows a phone on 2 of 8 rows
# until then. One long slice fills the whole backlog in ~4 minutes, once.
DETAIL_BUDGET_COLD = 260
DETAIL_KICK_S = 6 * 3600        # details advance on their own clock, not the list's
RETRY_BACKOFF_S = 600           # a failed sweep must not re-fire on the next page view
CHUNK = 40                      # rows per commit: never hold the write lock for a whole sweep
# Below this a list response is a truncation, not a directory: refusing to
# sweep means nobody gets marked absent from a bad payload.
MIN_LIST_ROWS = 50

_RUNNING = threading.Lock()     # one sweep at a time, list AND detail slice

# Closed vocabularies: an out-of-vocabulary argument is dropped rather than
# minting a series, the same rule app/feature_freshness.py follows. No label
# here ever carries a name, slug, netid or upstream URL.
OUTCOMES = {"list": ("attempt", "rejected", "committed", "failed"),
            "detail": ("attempt", "committed", "failed")}


def _record(stage, outcome):
    if outcome in OUTCOMES.get(stage, ()):
        metrics.inc("onesrm_faculty_refresh_total", stage=stage, outcome=outcome)


def _supplied(rec, raw):
    """Drop the keys the caller did not actually supply.

    `normalize_record` always emits every contract field, so without this an
    endpoint that simply does not carry `contact` (the list, since Oct 2026)
    logs an `:absent` row for it on every sweep — ~1000 rows a week at 259
    people, which buries real changes in the history panel.
    """
    keep = {"name", "name_norm", "_source"}
    return {k: v for k, v in rec.items() if k in keep or contract.wants(raw, k)}


def refresh_list(now=None):
    """Upsert every directory row, then mark the ones srmup dropped."""
    now = int(now or time.time())
    _record("list", "attempt")
    raw = fetch.fetch_list()
    recs = []
    for row in raw:
        rec = contract.normalize_record(row, "srmup-list")
        if rec:
            recs.append((rec, row))
    # Guard on what NORMALISED, and guard BEFORE writing: a payload whose rows
    # all fail normalisation (an upstream key rename) must change nothing at
    # all. Committing in chunks makes "undo it later" impossible, so refuse
    # first.
    if len(raw) < MIN_LIST_ROWS or len(recs) < MIN_LIST_ROWS:
        # A refusal is neither the success nor the attempt, and it writes
        # NOTHING to the table: no success stamp moves, nobody is marked
        # absent. The scheduler stamps `list_rejected_at` from the return value.
        _record("list", "rejected")
        log.warning("faculty list looked truncated (%d raw, %d normalised) — kept the old table",
                    len(raw), len(recs))
        return {"rows": len(raw), "skipped": True}
    seen, new, changed = [], 0, 0
    for i in range(0, len(recs), CHUNK):
        # One commit per chunk. A page view writes too (a view counter, a session
        # touch); holding the write lock across 259 upserts made that view wait
        # for the whole sweep, which is the lag the tab showed.
        with transaction():
            conn = db()
            for rec, row in recs[i:i + CHUNK]:
                res = merge.apply(conn, _supplied(rec, row), "srmup-list", now)
                seen.append(res["faculty_id"])
                new += res["action"] == "insert"
                changed += bool(res["changed"])
    with transaction():
        conn = db()
        gone = merge.mark_absent(conn, seen, "srmup-list", now)
        store.meta_set(conn, "list_refreshed_at", now)
    _record("list", "committed")
    log.info("faculty list: %d rows, %d new, %d changed, %d gone",
             len(raw), new, changed, len(gone))
    return {"rows": len(raw), "new": new, "changed": changed, "gone": len(gone)}


def ensure_feedback_roster(now=None):
    """Give every teacher a student's feedback form names a row of their own.

    srmup drops people — five went between October and December 2026. A student
    whose teacher is gone upstream saw nothing under "Your teachers" for someone
    they sat in class with, because the directory only ever knew srmup's list.

    The names are already ours (every synced account stores its mid-sem map), so
    this pass costs no requests and runs after the sweep. A stub carries a name
    and nothing else: it is marked absent upstream, it has no phone or email,
    and a real record overwrites it the moment srmup publishes that person.
    """
    now = int(now or time.time())
    conn = db()
    maps = [r["faculty_map_json"] for r in
            conn.execute("SELECT faculty_map_json FROM users WHERE faculty_map_json<>''")]
    names, seen = [], set()
    for raw_map in maps:
        try:
            faculty_map = json.loads(raw_map)
        except (ValueError, TypeError):
            continue
        for name in contract.staff_names(faculty_map):
            nn = contract.name_norm(name)
            if nn and nn not in seen:
                seen.add(nn)
                names.append(name)
    # The same matcher the tab uses, so a stub is never a duplicate of a real
    # row under a titled name: "Kumar Harsh" is "Mr. Kumar Harsh", not a second
    # person. Exact name_norm equality could not see that — it keeps honorifics.
    index = search.build(store.index_rows(conn))
    chosen = []
    for name in names:
        # Against the real rows first, then against the stubs already chosen, so
        # two spellings of one person cannot create two rows.
        if search.best(index, name) or any(search.same_person(name, c) for c in chosen):
            continue
        chosen.append(name)
    with transaction():
        conn = db()
        for name in chosen:
            conn.execute(
                "INSERT INTO faculty (name, name_norm, srmup_present, first_seen, last_seen)"
                " VALUES (?, ?, 0, ?, ?)", (name, contract.name_norm(name), now, now))
    added = len(chosen)
    if added:
        log.info("faculty roster: %d teachers known only from feedback forms", added)
    return {"added": added}


def refresh_details(limit=DETAIL_BUDGET, now=None):
    """Fetch up to `limit` stale/missing profile pages, oldest first.

    Two per-row clocks, deliberately separate:

      * `profile_fetched_at` — the last SUCCESSFUL materialization. Only a
        stored profile advances it, so the age the page renders is the age of
        the data a reader actually sees.
      * `profile_attempt_at` — the retry throttle. A failed fetch stamps this
        and nothing else, so "we tried and it 404'd" cannot pass for "this CV
        is 30 days old today". Same one-request-per-TTL bound as before.

    A row is due when BOTH clocks have aged past `DETAIL_TTL_S`; ordering uses
    the newer of the two, so one dead page drops to the back of the queue
    instead of sitting at the front of every slice for ever.
    """
    now = int(now or time.time())
    _record("detail", "attempt")
    with transaction():
        # Stamped up front: a slice where every fetch fails must still buy the
        # kick its DETAIL_KICK_S quiet window, or the next page view re-fires
        # it. `detail_refreshed_at` stays untouched — it is the last good slice.
        store.meta_set(db(), "detail_attempt_at", now)
    conn = db()
    due = conn.execute(
        "SELECT id, employee_id, slug, detail_url FROM faculty"
        " WHERE srmup_present=1 AND (slug IS NOT NULL OR detail_url<>'')"
        "   AND profile_fetched_at < ? AND profile_attempt_at < ?"
        " ORDER BY MAX(profile_fetched_at, profile_attempt_at), id LIMIT ?",
        (now - DETAIL_TTL_S, now - DETAIL_TTL_S, limit)).fetchall()
    # 151 of 259 rows carry a slug but no URL, because the list endpoint does not
    # publish one. `srmup.in/faculty/<slug>` 404s for all of them: the detail page
    # lives at `/academics/departments/<dept>/faculty/<slug>`, and only the
    # sitemap knows the department. Without this map the sweep spent a request on
    # each of them, got a 404, stamped it, and never came back for 30 days.
    by_slug = {}
    try:
        for u in fetch.sitemap_detail_urls():
            by_slug[contract.slug_from_url(u)] = u
    except Exception as e:                      # the sitemap is an optimisation
        log.warning("faculty sitemap unavailable: %s", str(e)[:120])
    done = 0
    for row in due:
        url = row["detail_url"] or by_slug.get(row["slug"] or "") or f"{fetch.LIST_URL}/{row['slug']}"
        try:
            profile = fetch.fetch_profile(url)
        except Exception as e:                  # one dead page must not stop the slice
            # Neither the URL nor the message reaches telemetry: a requests error
            # spells the full detail URL, which carries the department and the
            # person's slug. The row id finds it in the DB, and the class is the
            # actionable split (404 vs timeout vs bad JSON).
            log.warning("faculty detail failed id=%s error=%s", row["id"], type(e).__name__)
            _record("detail", "failed")
            # Push the retry a whole TTL out through the ATTEMPT clock: a slug
            # that 404s on the rebuilt path (the sitemap is the authority, the
            # short form is not) would otherwise be re-requested on every run,
            # for ever — while the last-good clock keeps saying when real data
            # actually landed.
            with transaction():
                db().execute("UPDATE faculty SET profile_attempt_at=? WHERE id=?", (now, row["id"]))
            continue
        # `__url` is the name the contract maps detail_url and slug from: passing
        # `detail_url` alone stored nothing, so 151 rows kept re-resolving their
        # URL from the sitemap on every run.
        payload = {**profile, "__url": url}
        rec = contract.normalize_record(payload, "srmup-detail")
        with transaction():
            # db(), not the connection this function opened: outside a request
            # `transaction()` owns a FRESH connection, and writing through the
            # outer one left every profile uncommitted and silently lost.
            tx = db()
            fid = row["id"]
            if rec:
                # The apply can FOLD this row into the one that owns its
                # employee_id, which deletes the id we selected. Re-resolve from
                # the result or the profile we just spent a request on is
                # written to a row that no longer exists.
                fid = merge.apply(tx, _supplied(rec, payload), "srmup-detail", now)["faculty_id"]
            wrote = merge.apply_profile(tx, fid, profile, "srmup-detail", now)
            tx.execute("UPDATE faculty SET profile_attempt_at=? WHERE id=?", (now, fid))
        if wrote:                               # only a stored profile is a success
            done += 1
            _record("detail", "committed")
    if done:
        with transaction():
            store.meta_set(db(), "detail_refreshed_at", now)
    log.info("faculty details: %d/%d refreshed", done, len(due))
    return {"due": len(due), "done": done}


def seed(dirpath, now=None):
    """Load the October 2026 dumps — the only copy of the phone numbers.

    srmup dropped `contact` from `/faculty` in October, so a mirror built from
    live data alone would have no phone numbers until every detail page was
    visited. The seed is what makes the tab useful on day one.
    """
    now = int(now or time.time())
    records = fetch.seed_records(dirpath)
    new = 0
    with transaction():
        conn = db()
        for raw in records:
            rec = contract.normalize_record(raw, "seed-2026-10")
            if not rec:
                continue
            res = merge.apply(conn, _supplied(rec, raw), "seed-2026-10", now)
            new += res["action"] == "insert"
            if raw.get("profile"):
                merge.apply_profile(conn, res["faculty_id"], raw["profile"], "seed-2026-10", now)
        store.meta_set(conn, "list_refreshed_at", 0)     # live sweep still owed
    log.info("faculty seed: %d records, %d new", len(records), new)
    return {"records": len(records), "new": new}


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _detail_budget(conn):
    """The whole backlog once while the mirror is cold, then the weekly drip."""
    st = store.stats(conn)
    return DETAIL_BUDGET_COLD if st["phones"] * 2 < st["present"] else DETAIL_BUDGET


def _due(conn, now=None):
    """(list sweep owed, detail slice owed). Both honour their failure backoff."""
    now = now or time.time()
    stamp = _int(store.meta_get(conn, "list_refreshed_at"))
    attempt = _int(store.meta_get(conn, "list_attempt_at"))
    want_list = now - stamp >= LIST_TTL_S and now - attempt >= RETRY_BACKOFF_S
    # The newer of "last good" and "last tried": a slice where the whole
    # directory 404'd must not be re-fired on the next page view, and a slice
    # that stored nothing must not read as a successful refresh either.
    detail = max(_int(store.meta_get(conn, "detail_refreshed_at")),
                 _int(store.meta_get(conn, "detail_attempt_at")))
    want_details = now - detail >= DETAIL_KICK_S
    return want_list, want_details


def kick_if_stale(conn):
    """Start one background sweep when the list or the details are stale.

    Mirrors auto_sync_kick_if_stale: the request returns immediately, the page
    renders what the table already holds, and the next visit sees the new rows.

    Two clocks, not one. Gating the detail pages behind the LIST's seven-day TTL
    meant a cold mirror filled 40 phones a week, so "Your teachers" showed a
    number on 2 of 8 rows. Details now advance on their own six-hour clock.

    A failed attempt is stamped and backs off, because a fresh install starts
    with `list_refreshed_at = 0`: without this every page view re-fired a sweep
    that could not succeed, which is what "stuck on 6h ago" and the lag were.

    One lock covers the list sweep AND the detail slice, released only when the
    thread's last stage has finished. It used to release after the list, so the
    next page view could start a second detail slice while 260 profile requests
    were still in flight — two slices spending the same requests and racing the
    same rows.
    """
    want_list, want_details = _due(conn)
    if not want_list and not want_details:
        return False
    if not _RUNNING.acquire(blocking=False):
        return False

    def run():
        try:
            if want_list:
                try:
                    with transaction():      # stamp the attempt first: a failure must back off
                        store.meta_set(db(), "list_attempt_at", int(time.time()))
                    if refresh_list().get("skipped"):
                        # A truncated payload is refused, not failed: same quiet
                        # window, different evidence, and no success stamp.
                        with transaction():
                            store.meta_set(db(), "list_rejected_at", int(time.time()))
                    ensure_feedback_roster()
                except Exception as e:
                    _record("list", "failed")
                    log.warning("faculty background refresh failed: %s", str(e)[:160])
            # Then spend one bounded slice of detail pages. Without this the tab
            # would render a directory whose profiles have no About, education or
            # publications until somebody ran the CLI — the list endpoint carries
            # none of that.
            try:
                refresh_details(limit=_detail_budget(db()))
            except Exception as e:
                log.warning("faculty detail slice failed: %s", str(e)[:160])
        finally:
            _RUNNING.release()

    try:
        threading.Thread(target=run, daemon=True, name="faculty-refresh").start()
    except RuntimeError:
        _RUNNING.release()      # thread start failed: never leak the lock
        raise
    return True


def main(argv=None):
    """Operator path: run the sweep by hand, or load the October dumps.

    This runs in its own process, so it cannot see `_RUNNING` — the lock is
    in-process, not a DB claim. A manual run may therefore overlap a web kick,
    and the coordination is deliberately "at most duplicated work, never lost
    data": the list upsert is idempotent per person, the detail slice is
    committed per row, and both stages re-read the clocks they write. The one
    thing the CLI DOES share with the background path is those clocks —
    `refresh_details` stamps `detail_attempt_at`, so a manual slice also buys
    the kick its quiet window instead of the two chasing each other.
    """
    ap = argparse.ArgumentParser(description="Refresh the shared faculty mirror")
    ap.add_argument("--seed", metavar="DIR", help="load the October 2026 dumps first")
    ap.add_argument("--details", type=int, default=0, help="detail pages to refresh")
    ap.add_argument("--list-only", action="store_true", help="skip detail pages")
    args = ap.parse_args(argv)
    if args.seed:
        print("seed:", seed(args.seed))
    if not args.list_only:
        print("list:", refresh_list())
        print("roster:", ensure_feedback_roster())
    # `--list-only` used to gate the details as well, so `--list-only --details N`
    # refreshed nothing at all while its help promised the opposite.
    if args.details or not args.list_only:
        print("details:", refresh_details(limit=args.details or DETAIL_BUDGET))
    conn = connect()
    try:
        print("stats:", store.stats(conn))
    finally:
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
