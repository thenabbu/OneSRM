"""faculty tab suite — /faculty, its search, one profile, and the two writes.

Offline: no portal, no socket. The directory is the October 2026 dump under
/opt/data/faculty, seeded into a temp DATA_DIR; a session is minted here.

Contract:
  * browse renders the shared directory and its footer count matches the table
  * search finds a real name and a miss is a message, never a 500
  * a department browse shows only that department's rows
  * one profile carries Reach them / Room / Teaches and a mailto: link
  * POST /faculty/room and /faculty/taught redirect back with the confirmation
    and write exactly one row
  * /shell/faculty keeps the page shape and leaks no phone or name
  * anonymous GET/POST are redirected to /login and write nothing
Runner style: check(name, fn) + FAILS + sys.exit(1) (test_healthz).
"""
import atexit
import hashlib
import os
import re
import secrets
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

import faculty_fixtures  # noqa: E402

FACULTY_DUMPS = faculty_fixtures.srmup_dumps()

TMP = tempfile.mkdtemp(prefix="osrm-faculty-tab-")
os.environ["DATA_DIR"] = TMP   # test_audit_findings: no test DBs in-tree
os.environ["OCR_PREWARM"] = "0"
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

import app.app as A  # noqa: E402
import app.db as DB  # noqa: E402
from app.faculty import refresh, store  # noqa: E402

SEED_DIR = FACULTY_DUMPS
NETID = "zz9999"

FAILS = []
TOTAL = [0]


def check(name, fn):
    TOTAL[0] += 1
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")
    except Exception as e:
        FAILS.append(name)
        print(f"FAIL  {name}: raised {type(e).__name__}: {e}")


def _one(sql, args=()):
    """One row straight from the test DB (own connection, closed here)."""
    c = DB.connect()
    try:
        return c.execute(sql, args).fetchone()
    finally:
        c.close()


def _all(sql, args=()):
    c = DB.connect()
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def _mint_client():
    """Seed the directory, mint one session, return a logged-in test client."""
    with A.app.app_context():
        DB.ensure_user_row(NETID, "x")
        refresh.seed(SEED_DIR)
        # seed() leaves list_refreshed_at=0 ("live sweep still owed"); this suite
        # is offline, so record the sweep or every page load kicks a background
        # fetch to srmup.
        with DB.transaction():
            store.meta_set(DB.db(), "list_refreshed_at", int(time.time()))
    token = secrets.token_hex(16)
    with A.app.app_context():
        DB.create_session(hashlib.sha256(token.encode()).hexdigest(), NETID,
                          int(time.time()), int(time.time()) - 86400)
    cl = A.app.test_client()
    cl.set_cookie("srm_session", token)
    return cl


CLIENT = _mint_client()


def _first_person():
    """(employee_id, official_email) of the first row that has an id."""
    r = _one("SELECT employee_id, official_email FROM faculty"
             " WHERE srmup_present=1 AND employee_id<>'' ORDER BY name_norm LIMIT 1")
    assert r, "the seeded directory is empty"
    return r[0], r[1]


def _fid(key):
    return _one("SELECT id FROM faculty WHERE employee_id=?", (key,))[0]


# ── read path ───────────────────────────────────────────────────────────────
def t_page():
    r = CLIENT.get("/faculty")
    body = r.get_data(as_text=True)
    assert r.status_code == 200, f"GET /faculty must be 200, got {r.status_code}"
    for needle in ('id="tab-faculty"', "Browse by department", "listed on srmup"):
        assert needle in body, f"/faculty is missing {needle!r}"


def t_footer_count():
    body = CLIENT.get("/faculty").get_data(as_text=True)
    m = re.search(r"(\d+)\s+listed on srmup", body)
    assert m, "the footer count is not rendered"
    present = _one("SELECT COUNT(*) FROM faculty WHERE srmup_present=1")[0]
    assert int(m.group(1)) == present, \
        f"footer says {m.group(1)} but the table has {present} present rows"


def t_search_hit():
    r = CLIENT.get("/faculty?q=diwedi")
    body = r.get_data(as_text=True)
    assert r.status_code == 200, r.status_code
    assert "Dr. Pushpendra Kumar Dwivedi" in body, "q=diwedi did not find Dwivedi"


def t_search_miss():
    r = CLIENT.get("/faculty?q=zzzzqqq")
    body = r.get_data(as_text=True)
    assert r.status_code == 200, f"a miss must still render 200, got {r.status_code}"
    assert "Nothing matched" in body, "a miss must render the empty-state message"
    assert "Traceback" not in body, "the miss page carries a traceback"
    assert "Internal Server Error" not in body, "the miss page is a 500"


def t_dept_only_cse():
    r = CLIENT.get("/faculty?dept=cse")
    body = r.get_data(as_text=True)
    assert r.status_code == 200, r.status_code
    assert body.count("fac-avatar") > 50, \
        f"only {body.count('fac-avatar')} avatars on the cse browse"
    rows = body.split('class="fac-hit"')[1:]          # one chunk per rendered row
    assert rows, "the cse browse rendered no rows"
    wrong = [ch.split("</a>")[0] for ch in rows
             if "Computer Science" not in ch.split("</a>")[0]]
    assert not wrong, f"{len(wrong)} cse rows do not say Computer Science: {wrong[0]!r}"


def t_profile():
    key, email = _first_person()
    assert email, f"{key} has no official_email — cannot assert the mailto link"
    r = CLIENT.get(f"/faculty?p={key}")
    body = r.get_data(as_text=True)
    assert r.status_code == 200, f"profile {key} must be 200, got {r.status_code}"
    for needle in ("Reach them", "Room", "Teaches"):
        assert needle in body, f"profile {key} is missing {needle!r}"
    assert f"mailto:{email}" in body, f"profile {key} has no mailto:{email} link"


# ── write path ──────────────────────────────────────────────────────────────
def t_room_write():
    key, _ = _first_person()
    r = CLIENT.post("/faculty/room", data={"p": key, "room": "402", "block": "B"})
    assert r.status_code == 302, f"a write must redirect, got {r.status_code}"
    loc = r.headers.get("Location") or ""
    assert "saved=room" in loc, f"redirect does not carry saved=room: {loc}"
    body = CLIENT.get(loc).get_data(as_text=True)
    assert "Room saved" in body, "the confirmation line is missing after the redirect"
    n = _one("SELECT COUNT(*) FROM faculty_rooms WHERE faculty_id=?", (_fid(key),))[0]
    assert n == 1, f"expected exactly 1 faculty_rooms row, got {n}"


def t_browser_shaped_write():
    """A native form POST as a BROWSER sends it: Origin null, Sec-Fetch-Site same-origin.

    Chromium sends `Origin: null` for a plain same-origin <form method="post">,
    and the global cross-site guard (app/edge.py) refuses an Origin it cannot
    verify. The Faculty paths are in its exempt list for that reason; without
    the exemption a real user's room claim is a 403 JSON body in a blank tab —
    which is exactly what a Playwright submit found, and what a header-less test
    client can never see.
    """
    key, _ = _first_person()
    time.sleep(2.1)                       # the per-netid write floor
    r = CLIENT.post("/faculty/room", data={"p": key, "room": "110", "block": "A"},
                    headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 302, f"browser-shaped POST refused: {r.status_code} {r.get_data(as_text=True)[:120]}"
    assert "saved=room" in (r.headers.get("Location") or ""), r.headers.get("Location")


def t_cross_site_write_refused():
    """...and a genuinely cross-site POST is still refused, exemption or not."""
    key, _ = _first_person()
    time.sleep(2.1)
    r = CLIENT.post("/faculty/room", data={"p": key, "room": "999", "block": "Z"},
                    headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403, f"a cross-site POST must be refused, got {r.status_code}"
    n = _one("SELECT COUNT(*) FROM faculty_rooms WHERE room='999'")[0]
    assert n == 0, "a cross-site POST wrote a row"


def t_taught_write():
    # The route has its own 2s per-netid write floor; t_room_write just spent it.
    time.sleep(2.1)
    key, _ = _first_person()
    r = CLIENT.post("/faculty/taught", data={"p": key, "subject_name": "Cloud Computing",
                                            "subject_code": "21CSE301", "branch": "CSE"})
    assert r.status_code == 302, f"a write must redirect, got {r.status_code}"
    loc = r.headers.get("Location") or ""
    assert "saved=taught" in loc, f"redirect does not carry saved=taught: {loc}"
    body = CLIENT.get(loc).get_data(as_text=True)
    assert "Cloud Computing" in body, "the saved subject is not on the detail page"


# ── offline shell + auth ────────────────────────────────────────────────────
def t_shell_no_leak():
    r = CLIENT.get("/shell/faculty")
    body = r.get_data(as_text=True)
    assert r.status_code == 200, f"GET /shell/faculty must be 200, got {r.status_code}"
    assert 'id="tab-faculty"' in body, "the shell lost the panel"
    phones = re.findall(r"\b[6-9]\d{9}\b", body)
    assert not phones, f"the shell leaks phone numbers: {phones[:5]}"
    names = [r[0] for r in _all("SELECT name FROM faculty WHERE srmup_present=1"
                                " ORDER BY name_norm LIMIT 3")]
    leaked = [n for n in names if n in body]
    assert not leaked, f"the shell leaks seeded names: {leaked}"


def t_anon_get():
    r = A.app.test_client().get("/faculty")
    assert r.status_code == 302, f"anonymous /faculty must redirect, got {r.status_code}"
    assert "/login" in (r.headers.get("Location") or ""), r.headers.get("Location")
    assert "Reach them" not in r.get_data(as_text=True), "the redirect body leaked the panel"


def t_anon_post():
    key, _ = _first_person()
    before = _one("SELECT COUNT(*) FROM faculty_rooms")[0]
    r = A.app.test_client().post("/faculty/room",
                                 data={"p": key, "room": "999", "block": "Z"})
    assert r.status_code == 302, f"anonymous POST must redirect, got {r.status_code}"
    assert "/login" in (r.headers.get("Location") or ""), r.headers.get("Location")
    after = _one("SELECT COUNT(*) FROM faculty_rooms")[0]
    assert after == before, f"an anonymous POST wrote a room row ({before} -> {after})"


def t_saved_lines():
    bad = CLIENT.get("/faculty?saved=bad").get_data(as_text=True)
    assert "That value was not accepted" in bad, "saved=bad does not render the rejection line"
    slow = CLIENT.get("/faculty?saved=slow").get_data(as_text=True)
    assert "That was a bit fast" in slow, "saved=slow does not render the rate-limit line"


for name, fn in [
    ("/faculty: 200, tab panel + browse rail + footer", t_page),
    ("footer count == COUNT(*) WHERE srmup_present=1", t_footer_count),
    ("search q=diwedi finds Dr. Pushpendra Kumar Dwivedi", t_search_hit),
    ("search q=zzzzqqq: 200, empty-state message, no traceback", t_search_miss),
    ("dept=cse: every rendered row is Computer Science, >50 rows", t_dept_only_cse),
    ("profile: Reach them / Room / Teaches + mailto: link", t_profile),
    ("POST /faculty/room: 302 saved=room, confirmation, 1 row", t_room_write),
    ("POST /faculty/taught: 302 saved=taught, subject on the page", t_taught_write),
    ("POST as a browser sends it (Origin null) is accepted", t_browser_shaped_write),
    ("a cross-site POST is still refused (403)", t_cross_site_write_refused),
    ("/shell/faculty: panel shape, no phone numbers, no names", t_shell_no_leak),
    ("anonymous GET /faculty -> /login, body has no panel", t_anon_get),
    ("anonymous POST /faculty/room -> /login, writes nothing", t_anon_post),
    ("saved=bad / saved=slow render their lines", t_saved_lines),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  faculty tab suite")
