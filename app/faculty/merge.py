"""Merge policy: upstream is a source, never the owner of the table.

Three rules, each one written because its opposite lost real data:

1. A sweep upserts only what it saw. It never truncates the table, so a
   directory that temporarily returns 12 rows cannot wipe 259.
2. A blank upstream value never clears a stored value. srmup dropped `contact`
   from `/faculty` in Oct 2026; a naive upsert would have phoned every record.
3. A person the upstream stops listing is marked absent, not removed. Five
   October records were gone by December; the students who had them bookmarked
   still need them.

Every stored change also lands in `faculty_field_history`, so "what changed,
when, and from which endpoint" needs no re-scrape to answer.
"""
import json
import time

from .contract import FIELDS

# Columns a record may overwrite. `name_norm` follows `name`; the profile blob
# is a document, not a field, and is applied by apply_profile().
_COLUMNS = FIELDS
_HISTORY_SKIP = ("name_norm",)
# The identity columns are UNIQUE, and SQLite counts '' as a value: three seed
# records have no slug, so storing '' would make the second insert collide with
# the first. Absent identity is NULL, which UNIQUE allows any number of.
_IDENTITY = ("employee_id", "slug")


def _history(conn, fid, field, old, new, source, now):
    conn.execute(
        "INSERT INTO faculty_field_history(faculty_id, field, old_value, new_value, source, observed_at)"
        " VALUES(?,?,?,?,?,?)", (fid, field, old, new, source, now))


def _row(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()


def resolve(conn, rec):
    """Existing row for this record: employee_id, then slug, then name+dept.

    employee_id first because it is the only key the portal never reuses. Slug
    second because that is what a detail page publishes even when the list row
    has a null employee_id. Name+dept is the last resort and only accepted when
    it is unambiguous.
    """
    eid, slug = rec.get("employee_id") or "", rec.get("slug") or ""
    if eid:
        r = _row(conn, "SELECT * FROM faculty WHERE employee_id=? AND employee_id<>''", (eid,))
        if r:
            return r
    if slug:
        r = _row(conn, "SELECT * FROM faculty WHERE slug=?", (slug,))
        if r:
            return r
    if rec.get("name_norm") and rec.get("department_code"):
        hits = conn.execute("SELECT * FROM faculty WHERE name_norm=? AND department_code=?",
                            (rec["name_norm"], rec["department_code"])).fetchall()
        if len(hits) == 1:
            return hits[0]
    return None


def _fold(conn, keep_id, drop_id, now, source):
    """Fold a duplicate row into `keep_id`, then remove the empty shell.

    This is the one `DELETE` in the module, and it never destroys data: every
    non-empty column of the dropped row is copied across first, its history and
    community rows are re-pointed, and the fold is recorded. The duplicate
    exists only because a detail page published a person before the list
    endpoint published their employee_id.
    """
    keep = _row(conn, "SELECT * FROM faculty WHERE id=?", (keep_id,))
    drop = _row(conn, "SELECT * FROM faculty WHERE id=?", (drop_id,))
    if not keep or not drop:
        return
    # Free the identity values FIRST: UNIQUE is checked on write, so copying
    # drop's slug onto keep collides with the row that still holds it — itself.
    conn.execute("UPDATE faculty SET employee_id=NULL, slug=NULL WHERE id=?", (drop_id,))
    for col in _COLUMNS:
        if col in _HISTORY_SKIP or col == "name":
            continue
        if not keep[col] and drop[col]:
            conn.execute(f"UPDATE faculty SET {col}=? WHERE id=?", (drop[col], keep_id))
            _history(conn, keep_id, col, "", drop[col], f"{source}:fold", now)
    for table in ("faculty_field_history", "faculty_rooms", "faculty_taught"):
        conn.execute(f"UPDATE {table} SET faculty_id=? WHERE faculty_id=?", (keep_id, drop_id))
    conn.execute("DELETE FROM faculty WHERE id=?", (drop_id,))
    _history(conn, keep_id, "duplicate_folded", str(drop_id), str(keep_id), source, now)


def apply(conn, rec, source, now=None):
    """Upsert one contract record. Returns {'action', 'faculty_id', 'changed'}."""
    now = int(now or time.time())
    row = resolve(conn, rec)
    if row is None:
        cols = list(_COLUMNS)
        vals = [(rec.get(c) or None) if c in _IDENTITY else (rec.get(c) or "") for c in cols]
        cur = conn.execute(
            f"INSERT INTO faculty({','.join(cols)}, name_norm, first_seen, last_seen)"
            f" VALUES({','.join('?' * len(cols))},?,?,?)",
            (*vals, rec["name_norm"], now, now))
        fid = cur.lastrowid
        _history(conn, fid, "created", "", rec["name"] or "", source, now)
        return {"action": "insert", "faculty_id": fid, "changed": ["*"]}

    fid = row["id"]
    changed = []
    # A record can teach a row a key it lacked (detail page before employee_id),
    # and the two keys can point at two rows — fold first, then update.
    if rec.get("employee_id") and not row["employee_id"]:
        other = _row(conn, "SELECT id FROM faculty WHERE employee_id=? AND id<>?",
                     (rec["employee_id"], fid))
        if other:
            _fold(conn, other["id"], fid, now, source)
            fid, row = other["id"], _row(conn, "SELECT * FROM faculty WHERE id=?", (other["id"],))
    # A slug that another row already holds means those two rows are the same
    # person: the detail page published them before the list endpoint did. The
    # row reached by employee_id is the strong one, so the slug-only row folds
    # into it. This must not require the strong row to HAVE a slug — that was
    # the bug that made the update below collide on UNIQUE(slug).
    if rec.get("slug"):
        other = _row(conn, "SELECT id FROM faculty WHERE slug=? AND id<>?", (rec["slug"], fid))
        if other:
            _fold(conn, fid, other["id"], now, source)
            row = _row(conn, "SELECT * FROM faculty WHERE id=?", (fid,))

    updates = {}
    for col in _COLUMNS:
        if col in _HISTORY_SKIP or col not in rec:
            continue
        new = rec.get(col) or ""
        old = row[col] or ""
        if new == old:
            continue
        if new == "":
            # Rule 2: absent upstream is not an instruction to erase.
            if old:
                _history(conn, fid, col, old, "", f"{source}:absent", now)
            continue
        updates[col] = new
        _history(conn, fid, col, old, new, source, now)
        changed.append(col)
    if rec.get("name") and rec["name"] != row["name"]:
        updates["name_norm"] = rec["name_norm"]
    updates["last_seen"] = now
    if not row["srmup_present"]:
        updates["srmup_present"] = 1
        updates["srmup_gone_since"] = None
        _history(conn, fid, "srmup_present", "0", "1", source, now)
        changed.append("srmup_present")
    sets = ",".join(f"{c}=?" for c in updates)
    conn.execute(f"UPDATE faculty SET {sets} WHERE id=?", (*updates.values(), fid))
    return {"action": "update" if changed else "touch", "faculty_id": fid, "changed": changed}


def apply_profile(conn, fid, profile, source="srmup-detail", now=None):
    """Store the rich detail document. Never downgrade a good blob to `{}`.

    The blob is a whole document, so it is not diffed field-by-field: the
    portal's own `{Status, Message, Data}` envelopes change shape more often
    than the facts inside them, and a per-field diff would log churn, not
    history. `profile_fetched_at` is what the UI reports as freshness.
    """
    now = int(now or time.time())
    if not isinstance(profile, dict) or not profile:
        return False
    row = _row(conn, "SELECT profile_json FROM faculty WHERE id=?", (fid,))
    if not row:
        return False
    blob = json.dumps(profile, ensure_ascii=False, sort_keys=True)
    if blob == (row["profile_json"] or ""):
        conn.execute("UPDATE faculty SET profile_fetched_at=? WHERE id=?", (now, fid))
        return False
    conn.execute("UPDATE faculty SET profile_json=?, profile_fetched_at=? WHERE id=?",
                 (blob, now, fid))
    return True


def mark_absent(conn, seen_ids, source="srmup-list", now=None):
    """After a FULL list sweep: everything unseen becomes absent, never deleted.

    Only call this with the id set of a complete sweep. A partial page or a
    failed fetch must not reach here — that is how a 12-row response would
    mark 247 people gone.
    """
    now = int(now or time.time())
    seen = set(seen_ids)
    gone = []
    for row in conn.execute(
            "SELECT id, name FROM faculty WHERE srmup_present=1 AND employee_id<>''").fetchall():
        if row["id"] in seen:
            continue
        conn.execute("UPDATE faculty SET srmup_present=0, srmup_gone_since=? WHERE id=?", (now, row["id"]))
        _history(conn, row["id"], "srmup_present", "1", "0", source, now)
        gone.append(row["id"])
    return gone
