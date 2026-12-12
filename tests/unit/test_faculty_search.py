"""faculty search suite — students type names from memory, so a near-miss must land.

Offline: fake rows only, no DB, no network.
Contract (block faculty/search):
  * typo net: 'diwedi' -> Dwivedi; honorifics optional in the query
  * two people sharing a name both come back, never merged
  * deterministic order, limit respected, garbage/blank query -> []
Runner style: check(name, fn) + dynamic TOTAL (test_healthz).
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from app.faculty import search as S  # noqa: E402
from app.faculty.contract import name_norm  # noqa: E402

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


CSE = "Department of Computer Science & Engineering"
MECH = "Department of Mechanical Engineering"


def _row(i, name, dept, code, email="", views=0):
    """A store.index_rows-shaped row, built the way the contract builds one."""
    return {"id": i, "employee_id": str(1000 + i), "slug": name_norm(name).replace(" ", "-"),
            "name": name, "name_norm": name_norm(name), "designation": "Professor",
            "department": dept, "department_code": code, "official_email": email,
            "phone": "", "profile_photo": "", "srmup_present": 1, "views": views}


ROWS = [
    _row(1, "Dr. ABHILASH", CSE, "cse", "abhilash@srmist.edu.in", 5),
    _row(2, "Dr. Pushpendra Kumar Dwivedi", CSE, "cse", "pushpendra.k@srmist.edu.in", 9),
    _row(3, "Dr. Abhilasha Singh", "Department of Electronics & Communication Engineering", "ece",
         "abhilasha.s@srmist.edu.in", 2),
    _row(4, "Dr. Abhinav Gupta", CSE, "cse", "abhinav.g@srmist.edu.in", 1),
    _row(5, "Dr. Amit Kukker", CSE, "cse", "amit.k@srmist.edu.in", 4),
    _row(6, "Mr. Amit Kukker", MECH, "me", "amit.kukker@srmist.edu.in", 6),
    _row(7, "Dr. Nazneen Fatima", CSE, "cse", "nazneen.f@srmist.edu.in", 3),
    _row(8, "Dr. Ravi Kumar", MECH, "mech", "ravi.k@srmist.edu.in"),
    _row(9, "Mr. Suresh Kumar", "Department of Civil Engineering", "civil", "suresh.k@srmist.edu.in"),
    _row(10, "Dr. Anjali Kumari", "Department of Electronics & Communication Engineering", "ece",
         "anjali.k@srmist.edu.in"),
    _row(11, "Prof. Meera Iyer", CSE, "cse", "meera.i@srmist.edu.in"),
    _row(12, "Dr. Suresh Babu", MECH, "mech", "suresh.b@srmist.edu.in"),
]
IDX = S.build(ROWS)


def ids(res):
    return [r["id"] for r in res]


# ── ranking ladder ──────────────────────────────────────────────────────────
def t_prefix_first():
    res = S.query(IDX, "abhilash")
    assert res, "no row for a plain prefix of a stored name"
    assert res[0]["id"] == 1, f"prefix hit must rank first, got {ids(res)}"
    assert res[0]["score"] == 500 and res[0]["why"] == "name", res[0]
    assert 3 in ids(res), f"the 500-scoring sibling must still be listed: {ids(res)}"


def t_typo_diwedi():
    res = S.query(IDX, "diwedi")
    assert res and res[0]["id"] == 2, f"'diwedi' must find Dwivedi, got {ids(res)}"
    assert res[0]["why"] == "fuzzy", res[0]


def t_token_order_irrelevant():
    res = S.query(IDX, "kumar pushpendra")
    assert res and res[0]["id"] == 2, f"word order must not matter, got {ids(res)}"
    assert res[0]["id"] == S.query(IDX, "pushpendra kumar diwedi")[0]["id"], "reversed/misspelt forms must agree"


def t_honorific_optional():
    with_dr = S.query(IDX, "dr abhilasha singh")
    without = S.query(IDX, "abhilasha singh")
    assert with_dr and without, f"{ids(with_dr)} / {ids(without)}"
    assert with_dr[0]["id"] == without[0]["id"] == 3, f"{ids(with_dr)} vs {ids(without)}"


def t_same_name_both_returned():
    res = S.query(IDX, "amit kukker")
    got = {r["id"] for r in res}
    assert {5, 6} <= got, f"both people must come back, got {ids(res)}"
    depts = {r["id"]: r["department_code"] for r in res if r["id"] in (5, 6)}
    assert depts == {5: "cse", 6: "me"}, f"two different people, never merged: {depts}"


def t_department():
    res = S.query(IDX, "mechanical")
    assert res, "no row for 'mechanical'"
    assert all("mechanical" in (r["department"] or "").lower() for r in res), \
        f"department search leaked other rows: {[(r['id'], r['department']) for r in res]}"
    assert res[0]["why"] == "dept", res[0]


# ── edges ───────────────────────────────────────────────────────────────────
def t_garbage():
    assert S.query(IDX, "zzzzqqq") == [], "garbage must match nothing"


def t_blank():
    assert S.query(IDX, "") == [] and S.query(IDX, "   ") == [], "blank query must match nothing"


def t_deterministic():
    a, b = S.query(IDX, "kumar"), S.query(IDX, "kumar")
    assert len(a) > 1, f"need a multi-row result to prove order: {ids(a)}"
    assert ids(a) == ids(b), f"{ids(a)} != {ids(b)}"


def t_limit():
    assert len(S.query(IDX, "kumar", limit=3)) == 3, "limit=3 must cap the list"


def t_refresh_caches():
    """refresh() rebuilds only when index_stamp moves."""
    calls = []
    orig = (S.store.index_stamp, S.store.index_rows)
    S.store.index_stamp = lambda conn: conn["stamp"]
    S.store.index_rows = lambda conn: calls.append(1) or ROWS
    try:
        a = S.refresh({"stamp": 1})
        b = S.refresh({"stamp": 1})
        c = S.refresh({"stamp": 2})
    finally:
        S.store.index_stamp, S.store.index_rows = orig
    assert a is b, "same stamp must reuse the cached index"
    assert c is not a and len(c.rows) == len(ROWS), "a moved stamp must rebuild"
    assert len(calls) == 2, f"expected 2 builds, got {len(calls)}"


for name, fn in [
    ("exact prefix: 'abhilash' ranks Dr. ABHILASH first", t_prefix_first),
    ("typo: 'diwedi' finds Dr. Pushpendra Kumar Dwivedi", t_typo_diwedi),
    ("token order irrelevant: 'kumar pushpendra' -> same person", t_token_order_irrelevant),
    ("honorific optional: 'dr abhilasha singh' == 'abhilasha singh'", t_honorific_optional),
    ("same name twice: both Amit Kukkers returned, not merged", t_same_name_both_returned),
    ("department: 'mechanical' returns Mechanical rows only", t_department),
    ("garbage query matches nothing and does not raise", t_garbage),
    ("blank / whitespace query matches nothing", t_blank),
    ("deterministic: two identical calls, identical order", t_deterministic),
    ("limit respected: limit=3 returns at most 3", t_limit),
    ("refresh(): rebuilds only when index_stamp moves", t_refresh_caches),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  faculty search suite")
