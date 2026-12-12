"""Faculty community writes: the room a professor sits in, and what they teach.

Plain form POSTs that redirect back, not JSON-and-fetch: the tab works with
JavaScript off, and a submitted claim survives a page reload that a fetch
response would have to reimplement in the template.

Trust boundary: only a signed-in student may write, every value is length- and
character-capped before it reaches the table, and a same-origin check rides on
top of the session cookie's SameSite=Lax (which alone already blocks a
cross-site form POST from authenticating).
"""
import time
from collections import defaultdict, deque

from flask import redirect, request, url_for

from ..app import get_current_user
from ..db import transaction
from ..faculty import contract, store
from . import FlatBlueprint

bp = FlatBlueprint("faculty", __name__)

# Per-netid write budget. A shared directory is a spam target once a tab is
# public, and a course of 30 honest reports is already a lot for one student.
_WRITES = defaultdict(deque)
_WINDOW_S, _MAX_WRITES, _MIN_GAP_S = 3600, 30, 2.0


def _too_fast(netid):
    """True when this netid has spent its budget or is hammering the form."""
    now = time.monotonic()
    dq = _WRITES[netid]
    while dq and now - dq[0] > _WINDOW_S:
        dq.popleft()
    if dq and now - dq[-1] < _MIN_GAP_S:
        return True
    if len(dq) >= _MAX_WRITES:
        return True
    dq.append(now)
    return False


def _same_origin():
    """Reject a cross-site POST before it can reach a write.

    The cookie already refuses to travel here (SameSite=Lax never sends on a
    cross-site POST); this is the cheap second lock, same shape the logout
    route uses for its GET.
    """
    sfs = (request.headers.get("Sec-Fetch-Site") or "").lower()
    origin = request.headers.get("Origin") or ""
    return not (sfs == "cross-site"
                or (origin and origin != "null" and not origin.endswith(request.host)))


def _back(key, saved):
    return redirect(url_for("faculty", p=key, saved=saved))


def _valid_text(value, limit, allow=""):
    """Printable, single-line, within the column's budget. '' when unacceptable."""
    s = (value or "").strip()
    if not s or len(s) > limit:
        return ""
    if any(c in s for c in "<>{}[]\\\"'`"):
        return ""
    if not all(c.isalnum() or c in " .-_/&" + allow for c in s):
        return ""
    return " ".join(s.split())


def post_room():
    netid = get_current_user()
    if not netid:
        return redirect("/login")
    key = (request.form.get("p") or "").strip()[:80]
    room = _valid_text(request.form.get("room"), 20)
    block = _valid_text(request.form.get("block"), 20)
    if not _same_origin():
        # Distinct from a bad value: this request did not come from our own page.
        return {"error": "cross-site request refused"}, 403
    if not room:
        return _back(key, "bad")
    if _too_fast(netid):
        return _back(key, "slow")
    from ..db import db
    conn = db()
    row = store.get(conn, key)
    if not row:
        return redirect("/faculty")
    with transaction():
        store.add_room(conn, row["id"], room, block, netid)
    return _back(store.url_key(row), "room")


def post_taught():
    netid = get_current_user()
    if not netid:
        return redirect("/login")
    key = (request.form.get("p") or "").strip()[:80]
    name = _valid_text(request.form.get("subject_name"), 80)
    code = _valid_text(request.form.get("subject_code"), 20)
    branch = _valid_text(request.form.get("branch"), 40)
    if not _same_origin():
        return {"error": "cross-site request refused"}, 403
    if not name:
        return _back(key, "bad")
    if _too_fast(netid):
        return _back(key, "slow")
    from ..db import db
    conn = db()
    row = store.get(conn, key)
    if not row:
        return redirect("/faculty")
    with transaction():
        store.add_taught(conn, row["id"], name, code, branch, netid,
                         cycle=contract.cycle_label())
    return _back(store.url_key(row), "taught")


bp.add_url_rule("/faculty/room", methods=["POST"], view_func=post_room)
bp.add_url_rule("/faculty/taught", methods=["POST"], view_func=post_taught)
