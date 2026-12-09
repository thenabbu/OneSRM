#!/usr/bin/env python3
"""Helper search suite — the pure fuzzy ranker (no network, no DB)."""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from app.helper.search import rank  # noqa: E402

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


ROWS = [
    {"code": "21CSC201J", "name": "Data Structures And Algorithm", "semester": 3, "href": "/a"},
    {"code": "21CSC201L", "name": "Data Structures and Algorithms Lab", "semester": 3, "href": "/b"},
    {"code": "21CSC205P", "name": "Database Management Systems", "semester": 4, "href": "/c"},
    {"code": "21ECC303J", "name": "Digital Signal Analysis", "semester": 5, "href": "/d"},
    {"code": "21CSC204J", "name": "Operating Systems", "semester": 4, "href": "/e"},
]


def t_exact_code():
    hits = rank(ROWS, "21CSC201J")
    assert hits[0]["name"] == "Data Structures And Algorithm", hits[:2]
    assert hits[0]["score"] == 1000, hits[0]
    assert hits[0]["href"] == "/a" and hits[0]["semester"] == 3, hits[0]


def t_partial_code():
    hits = rank(ROWS, "21CSC")
    assert len(hits) == 4, hits
    assert all(h["score"] == 900 for h in hits), hits
    assert "21CSC201J" in {h["code"] for h in hits}, hits


def t_misspelling():
    hits = rank(ROWS, "dat structurs")
    assert hits and hits[0]["name"] == "Data Structures And Algorithm", hits[:3]
    assert hits[0]["score"] >= 350, hits[0]


def t_acronym():
    hits = rank(ROWS, "dsa")
    assert hits and hits[0]["name"] == "Data Structures And Algorithm", hits[:3]
    assert hits[0]["score"] == 700, hits[0]


def t_partial_words():
    hits = rank(ROWS, "data str")
    assert hits and hits[0]["name"] == "Data Structures And Algorithm", hits[:3]


def t_exact_name():
    hits = rank(ROWS, "Data Structures And Algorithm")
    assert hits[0]["score"] == 650, hits[0]


def t_token_exact_beats_prefix():
    hits = rank(ROWS, "data")
    assert hits[0]["name"] == "Data Structures And Algorithm", hits[:3]
    assert hits[0]["score"] == 600, hits[0]


def t_no_match():
    assert rank(ROWS, "zzzqqq") == [], rank(ROWS, "zzzqqq")
    assert rank(ROWS, "   ") == [], rank(ROWS, "   ")
    assert rank([], "data") == [], rank([], "data")


def t_limit():
    hits = rank(ROWS, "data", limit=1)
    assert len(hits) == 1, hits


def t_no_mutation():
    before = [dict(r) for r in ROWS]
    rank(ROWS, "data")
    assert ROWS == before, "rank() must not mutate the catalog rows"


def test_helper_suite():
    """pytest shim: the module-level checks above are the real runner."""
    assert not FAILS, FAILS


for name, fn in [
    ("exact course code scores 1000 and ranks first", t_exact_code),
    ("partial code prefix matches every 21CSC subject", t_partial_code),
    ("misspelling 'dat structurs' still finds Data Structures", t_misspelling),
    ("acronym 'dsa' matches the subject initials", t_acronym),
    ("partial words 'data str' match", t_partial_words),
    ("exact full name scores 650", t_exact_name),
    ("exact name token outranks a mere prefix", t_token_exact_beats_prefix),
    ("junk / empty query -> []", t_no_match),
    ("limit is honoured", t_limit),
    ("rank() leaves catalog rows untouched", t_no_mutation),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  helper search suite")
