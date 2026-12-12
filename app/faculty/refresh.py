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
import logging
import threading
import time

from ..db import connect, db, transaction
from . import contract, fetch, merge, store

log = logging.getLogger("onesrm.faculty")

LIST_TTL_S = 7 * 86400          # the directory moves a few times a term
DETAIL_TTL_S = 30 * 86400       # a profile is a CV, not a feed
DETAIL_BUDGET = 40              # per run; ~40 s at the module's 1 req/s
# Below this a list response is a truncation, not a directory: refusing to
# sweep means nobody gets marked absent from a bad payload.
MIN_LIST_ROWS = 50

_RUNNING = threading.Lock()


def refresh_list(now=None):
    """Upsert every directory row, then mark the ones srmup dropped."""
    now = int(now or time.time())
    raw = fetch.fetch_list()
    if len(raw) < MIN_LIST_ROWS:
        log.warning("faculty list looked truncated (%d rows) — kept the old table", len(raw))
        return {"rows": len(raw), "skipped": True}
    seen, new, changed = [], 0, 0
    with transaction():
        conn = db()
        for row in raw:
            rec = contract.normalize_record(row, "srmup-list")
            if not rec:
                continue
            res = merge.apply(conn, rec, "srmup-list", now)
            seen.append(res["faculty_id"])
            new += res["action"] == "insert"
            changed += bool(res["changed"])
        gone = merge.mark_absent(conn, seen, "srmup-list", now)
        store.meta_set(conn, "list_refreshed_at", now)
    log.info("faculty list: %d rows, %d new, %d changed, %d gone",
             len(raw), new, changed, len(gone))
    return {"rows": len(raw), "new": new, "changed": changed, "gone": len(gone)}


def refresh_details(limit=DETAIL_BUDGET, now=None):
    """Fetch up to `limit` stale/missing profile pages, oldest first."""
    now = int(now or time.time())
    conn = db()
    due = conn.execute(
        "SELECT id, employee_id, slug, detail_url FROM faculty"
        " WHERE srmup_present=1 AND (slug IS NOT NULL OR detail_url<>'')"
        "   AND profile_fetched_at < ? ORDER BY profile_fetched_at, id LIMIT ?",
        (now - DETAIL_TTL_S, limit)).fetchall()
    done = 0
    for row in due:
        url = row["detail_url"] or f"{fetch.LIST_URL}/{row['slug']}"
        try:
            profile = fetch.fetch_profile(url)
        except Exception as e:                  # one dead page must not stop the slice
            log.warning("faculty detail failed for %s: %s", url, str(e)[:120])
            continue
        rec = contract.normalize_record({**profile, "detail_url": url}, "srmup-detail")
        with transaction():
            if rec:
                merge.apply(conn, rec, "srmup-detail", now)
            merge.apply_profile(conn, row["id"], profile, "srmup-detail", now)
        done += 1
    if done:
        with transaction():
            store.meta_set(conn, "detail_refreshed_at", now)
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
            res = merge.apply(conn, rec, "seed-2026-10", now)
            new += res["action"] == "insert"
            if raw.get("profile"):
                merge.apply_profile(conn, res["faculty_id"], raw["profile"], "seed-2026-10", now)
        store.meta_set(conn, "list_refreshed_at", 0)     # live sweep still owed
    log.info("faculty seed: %d records, %d new", len(records), new)
    return {"records": len(records), "new": new}


def kick_if_stale(conn):
    """Start one background list refresh when the mirror is older than the TTL.

    Mirrors auto_sync_kick_if_stale: the request returns immediately, the page
    renders what the table already holds, and the next visit sees the new rows.
    """
    try:
        stamp = int(store.meta_get(conn, "list_refreshed_at") or 0)
    except (TypeError, ValueError):
        stamp = 0
    if time.time() - stamp < LIST_TTL_S:
        return False
    if not _RUNNING.acquire(blocking=False):
        return False

    def run():
        try:
            refresh_list()
        except Exception as e:
            log.warning("faculty background refresh failed: %s", str(e)[:160])
        finally:
            _RUNNING.release()

    threading.Thread(target=run, daemon=True, name="faculty-refresh").start()
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description="Refresh the shared faculty mirror")
    ap.add_argument("--seed", metavar="DIR", help="load the October 2026 dumps first")
    ap.add_argument("--details", type=int, default=0, help="detail pages to refresh")
    ap.add_argument("--list-only", action="store_true", help="skip detail pages")
    args = ap.parse_args(argv)
    if args.seed:
        print("seed:", seed(args.seed))
    if not args.list_only:
        print("list:", refresh_list())
        n = args.details or DETAIL_BUDGET
        print("details:", refresh_details(limit=n))
    conn = connect()
    try:
        print("stats:", store.stats(conn))
    finally:
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
