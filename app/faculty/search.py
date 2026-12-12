"""Faculty name search — a student types a name from memory, so a near-miss must land.

Score ladder, the first rung a row clears is its score (nothing stacks):
  500 name starts with the whole query
  400 every query token is a prefix of its own row token
  300 every query token fuzzy-matches its own row token  (the typo net)
  200 department / department code
  150 email local part
  100 at least half the query tokens fuzzy-match       (wrong middle name)
Ties fall to views, then name_norm, so two identical calls return one order.
"""
import difflib
import re
import threading
from functools import lru_cache

from . import store
from .contract import name_norm

# Honorifics live in the stored name and are never required in the query.
# Already dotless: _SPLIT strips punctuation before the comparison.
_NOISE = {"dr", "mr", "mrs", "ms", "prof", "professor", "shri", "smt", "kum", "er"}
_SPLIT = re.compile(r"[^a-z0-9]+")
_RATIO = 0.72


def _split(value):
    return [t for t in _SPLIT.split((value or "").lower()) if t]


def _tokens(value):
    return [t for t in _split(value) if t not in _NOISE]


class Index:
    """Rows plus their precomputed match surfaces. Build it with build()."""

    def __init__(self, entries):
        self.rows = entries


def build(rows):
    """One pass per row: the surfaces query() compares against are computed once."""
    entries = []
    for r in rows or ():
        norm = r.get("name_norm") or name_norm(r.get("name"))
        toks = _tokens(norm)
        entries.append({
            "row": r,
            "norm": norm,               # raw form, honorifics included
            "name": " ".join(toks),     # honorific-free form
            "toks": toks,
            "dept": (r.get("department") or "").lower(),
            "code": (r.get("department_code") or "").lower(),
            "mail": (r.get("official_email") or "").split("@")[0].lower(),
        })
    return Index(entries)


def _prefix(q, t):
    return t.startswith(q)


@lru_cache(maxsize=8192)  # token pairs repeat across rows; a typing search runs per keystroke
def _fuzzy(a, b):
    """difflib ratio > 0.72, with a length-gap exit so most pairs cost nothing."""
    lo, hi = (a, b) if len(a) <= len(b) else (b, a)
    if 2.0 * len(lo) / (len(lo) + len(hi)) <= _RATIO:  # ratio can never exceed this
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() > _RATIO


def _claim(qtokens, toks, ok):
    """True when every query token can claim its own distinct row token."""
    used = [False] * len(toks)

    def walk(i):
        if i == len(qtokens):
            return True
        for j, t in enumerate(toks):
            if not used[j] and ok(qtokens[i], t):
                used[j] = True
                if walk(i + 1):
                    return True
                used[j] = False
        return False

    return walk(0)


def name_tokens(name):
    """Comparable name parts: no honorifics, no punctuation, nothing one-letter."""
    return {t for t in (name or "").lower().replace(".", " ").split()
            if len(t) > 1 and t not in _NOISE}


def same_person(a, b):
    """One name's parts contain the other's.

    Accepts 'Ashutosh Kumar Maurya' against 'Dr. Ashutosh Maurya' — the same
    person with a middle name short. Refuses 'Amit Garg' against 'Amit Kukker' —
    one shared token is a coincidence, not an identity. A flat score cut cannot
    tell those apart, because both land on the same fuzzy rung.
    """
    ta, tb = name_tokens(a), name_tokens(b)
    return bool(ta and tb and (ta <= tb or tb <= ta))


def best(index, name):
    """The row this name means, or None. The one place the guess is made."""
    for h in query(index, name, limit=4):
        if h.get("score", 0) >= 500 or same_person(h.get("name"), name):
            return h
    return None


def query(index, q, limit=20):
    """Ranked rows for a typed query, best first; a blank query matches nothing."""
    raw = _split(q)
    if not raw:
        return []
    qraw = " ".join(raw)
    qtokens = [t for t in raw if t not in _NOISE] or raw  # "dr" alone must still mean something
    qname = " ".join(qtokens)
    long_enough = len(qname) > 1  # single-letter substring hits would return the whole table
    hits = []
    for e in index.rows:
        if e["name"].startswith(qname) or e["norm"].startswith(qraw):
            score, why = 500, "name"
        elif _claim(qtokens, e["toks"], _prefix):
            score, why = 400, "name"
        elif _claim(qtokens, e["toks"], _fuzzy):
            score, why = 300, "fuzzy"
        elif long_enough and (qname in e["dept"] or e["code"].startswith(qname)):
            score, why = 200, "dept"
        elif long_enough and qname in e["mail"]:
            score, why = 150, "email"
        elif 2 * sum(1 for t in qtokens if any(_fuzzy(t, rt) for rt in e["toks"])) >= len(qtokens):
            score, why = 100, "fuzzy"
        else:
            continue
        hit = dict(e["row"])
        hit["score"] = score
        hit["why"] = why
        hits.append(hit)
    hits.sort(key=lambda r: (-r["score"], -(r.get("views") or 0), r.get("name_norm") or ""))
    limit = 20 if limit is None else int(limit)
    return hits[:max(0, limit)]


_CACHE = {"stamp": None, "index": None}
_LOCK = threading.Lock()


def refresh(conn):
    """The cached index, rebuilt only when the table's fingerprint moves."""
    stamp = store.index_stamp(conn)
    with _LOCK:
        if _CACHE["index"] is None or _CACHE["stamp"] != stamp:
            _CACHE["index"] = build(store.index_rows(conn))
            _CACHE["stamp"] = stamp
        return _CACHE["index"]
