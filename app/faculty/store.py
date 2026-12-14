"""Reads and community writes for the faculty tables.

The page never touches srmup: it reads this mirror. Community rows (rooms,
subjects taught) are attributed to the netid that filed them, so a wrong claim
is removable and a right one is corroborated by a second student instead of
being silently averaged in.
"""
import time

from .contract import clean_text, cycle_label, normalize_dept_code


# Community values are free text from a form. Normalise at the STORE, not only at
# the route: '402B' and '402b' are one room, and a netid that arrives in another
# case would double-count the same student's claim.
def _val(value, limit):
    return clean_text(value, limit)

INDEX_COLS = ("id, employee_id, slug, name, name_norm, designation, department,"
              " department_code, official_email, phone, profile_photo, srmup_present, views")


def _rows(cur):
    return [dict(r) for r in cur.fetchall()]


def index_rows(conn):
    """Every row the search index needs, present or absent upstream."""
    return _rows(conn.execute(f"SELECT {INDEX_COLS} FROM faculty ORDER BY name_norm"))


def index_stamp(conn):
    """Cheap fingerprint of the table, so the in-process index can self-expire."""
    r = conn.execute("SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(SUM(length(name)),0)"
                     " FROM faculty").fetchone()
    return tuple(r) if r else (0, 0, 0)


def get(conn, key):
    """One row by employee_id, slug, or numeric id — the URL key is any of them."""
    k = clean_text(key, 80)
    if not k:
        return None
    r = conn.execute("SELECT * FROM faculty WHERE employee_id=?", (k,)).fetchone()
    if not r and k[:1] == "i" and k[1:].isdigit():
        r = conn.execute("SELECT * FROM faculty WHERE id=?", (int(k[1:]),)).fetchone()
    if not r:
        r = conn.execute("SELECT * FROM faculty WHERE slug=?", (k.lower(),)).fetchone()
    return dict(r) if r else None


def url_key(row):
    """The public identifier: employee_id, else slug, else a namespaced row id.

    The `i` prefix keeps the numeric fallback out of the employee_id namespace:
    a three-digit employee id and a three-digit row id would otherwise resolve
    to the same URL, and the employee row always won.
    """
    return row.get("employee_id") or row.get("slug") or f"i{row.get('id') or ''}"


def top_viewed(conn, limit=6):
    return _rows(conn.execute(f"SELECT {INDEX_COLS} FROM faculty WHERE views>0"
                              " ORDER BY views DESC, name_norm LIMIT ?", (limit,)))


def bump_view(conn, fid):
    conn.execute("UPDATE faculty SET views=views+1, last_viewed=? WHERE id=?",
                 (int(time.time()), fid))


def dept_counts(conn):
    """Present rows per department, biggest first — the browse rail."""
    return _rows(conn.execute(
        "SELECT department_code, COUNT(*) n FROM faculty WHERE srmup_present=1"
        " GROUP BY department_code ORDER BY n DESC"))


def labels(conn):
    """code -> long department name, taken from the rows themselves."""
    out = {}
    for r in conn.execute("SELECT department_code, department, COUNT(*) n FROM faculty"
                          " WHERE department<>'' GROUP BY department_code, department"
                          " ORDER BY n DESC"):
        out.setdefault(r["department_code"], r["department"].replace("Department of ", "").strip())
    return out


def stats(conn):
    r = conn.execute("SELECT COUNT(*) total, COALESCE(SUM(srmup_present),0) present,"
                     " COALESCE(SUM(1-srmup_present),0) absent,"
                     " COALESCE(SUM(phone<>''),0) phones FROM faculty").fetchone()
    m = {k: v for k, v in conn.execute("SELECT key, value FROM faculty_meta").fetchall()}
    return {"total": r["total"], "present": r["present"], "absent": r["absent"],
            "phones": r["phones"],
            "list_refreshed_at": int(m.get("list_refreshed_at") or 0),
            "list_rejected_at": int(m.get("list_rejected_at") or 0),
            "detail_refreshed_at": int(m.get("detail_refreshed_at") or 0),
            "detail_attempt_at": int(m.get("detail_attempt_at") or 0)}


def coverage(conn):
    """Share of present rows whose freshness clock is backed by a stored profile.

    The number the mirror is judged on: a directory where every row's About and
    publications came from a real detail page, not a stamped-and-404'd clock.
    """
    r = conn.execute(
        "SELECT COALESCE(SUM(srmup_present),0) present,"
        " COALESCE(SUM(CASE WHEN srmup_present=1 AND profile_json<>'' THEN 1 ELSE 0 END),0) covered"
        " FROM faculty").fetchone()
    return (r["covered"] / r["present"]) if r["present"] else 0.0


def meta_get(conn, key):
    r = conn.execute("SELECT value FROM faculty_meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else ""


def meta_set(conn, key, value):
    conn.execute("INSERT INTO faculty_meta(key,value) VALUES(?,?)"
                 " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


# --- community: where the professor sits -----------------------------------

def rooms(conn, fid):
    """One row per distinct room: how many students reported it, newest first.

    Ranked by report count, then recency: three students agreeing on 402-B
    outranks one stale claim, and a tie falls back to the fresher claim.
    """
    return _rows(conn.execute(
        "SELECT room, block, COUNT(*) reports, MAX(created_at) last_at"
        " FROM faculty_rooms WHERE faculty_id=? AND retracted=0"
        " GROUP BY room, block ORDER BY reports DESC, last_at DESC", (fid,)))


def add_room(conn, fid, room, block, netid, now=None):
    now = int(now or time.time())
    conn.execute("INSERT INTO faculty_rooms(faculty_id, room, block, netid, created_at)"
                 " VALUES(?,?,?,?,?) ON CONFLICT(faculty_id, room, block, netid)"
                 " DO UPDATE SET created_at=excluded.created_at, retracted=0",
                 (fid, _val(room, 20).upper(), _val(block, 20).upper(),
                  _val(netid, 20).lower(), now))


# --- community: what the professor teaches ---------------------------------

def taught(conn, fid):
    return _rows(conn.execute(
        "SELECT subject_name, subject_code, branch, semester_cycle, COUNT(*) reports,"
        " MAX(created_at) last_at FROM faculty_taught WHERE faculty_id=? AND retracted=0"
        " GROUP BY subject_name, subject_code, branch, semester_cycle"
        " ORDER BY semester_cycle DESC, reports DESC", (fid,)))


def add_taught(conn, fid, subject_name, subject_code, branch, netid, cycle=None, now=None):
    now = int(now or time.time())
    # A later claim with a blank code must not erase the code an earlier claim
    # supplied (rule 2, applied to community data): COALESCE keeps the old one.
    conn.execute("INSERT INTO faculty_taught(faculty_id, subject_name, subject_code, branch,"
                 " semester_cycle, netid, created_at) VALUES(?,?,?,?,?,?,?)"
                 " ON CONFLICT(faculty_id, subject_name, semester_cycle, netid)"
                 " DO UPDATE SET created_at=excluded.created_at,"
                 " subject_code=COALESCE(NULLIF(excluded.subject_code,''), subject_code),"
                 " branch=COALESCE(NULLIF(excluded.branch,''), branch), retracted=0",
                 (fid, _val(subject_name, 80), _val(subject_code, 20).upper(),
                  _val(branch, 40), cycle or cycle_label(), _val(netid, 20).lower(), now))


def split_taught(rows):
    """(this cycle, archive) minus the cycle labels themselves.

    'Expires after every sem cycle' means the section moves, not the row: the
    current cycle renders expanded, everything older collapses into archive.
    """
    cur = cycle_label()
    now, old = [], []
    for r in rows:
        (now if r["semester_cycle"] == cur else old).append(r)
    return now, old


def history(conn, fid, limit=60):
    return _rows(conn.execute(
        "SELECT field, old_value, new_value, source, observed_at FROM faculty_field_history"
        " WHERE faculty_id=? ORDER BY observed_at DESC, id DESC LIMIT ?", (fid, limit)))


def room_for_netid(conn, fid, netid):
    r = conn.execute("SELECT room, block FROM faculty_rooms WHERE faculty_id=? AND netid=?"
                     " AND retracted=0", (fid, netid)).fetchone()
    return dict(r) if r else None


def dept_of(code):
    return normalize_dept_code(code)
