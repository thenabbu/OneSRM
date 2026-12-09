"""Fuzzy subject ranking for the Helper search box. Pure: no network, no DB.

Score ladder (highest match wins, so a code hit always outranks a name hit):
  1000 exact code          900 code prefix        800 code substring
   700 name acronym        650 name exact         600 name token exact
   550 name token prefix   500 name substring     450 every query token is
                                                        a name-token prefix
   400 - 50*edit distance  typo inside a longer word (threshold grows with
                                                        the token length)
"""
import re

_WORD = re.compile(r"[^a-z0-9]+")
# initials skip filler words so "Data Structures And Algorithm" reads as DSA
_STOP = {"a", "an", "and", "for", "in", "of", "on", "the", "to"}


def _tokens(s):
    return [t for t in _WORD.split((s or "").lower()) if t]


def _code(s):
    return _WORD.sub("", (s or "").lower())


def _lev(a, b, cap):
    """Levenshtein with a cheap length-gap exit; only called on small tokens."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _score(entry, qcode, qtokens):
    code = _code(entry.get("code"))
    ntokens = _tokens(entry.get("name"))
    best = 0

    if qcode and code:
        if code == qcode:
            best = 1000
        elif code.startswith(qcode):
            best = 900
        elif qcode in code:
            best = 800

    qjoined = "".join(qtokens)
    if ntokens and "".join(t[0] for t in ntokens if t not in _STOP) == qjoined:
        best = max(best, 700)
    if ntokens and " ".join(ntokens) == " ".join(qtokens):
        best = max(best, 650)
    # Multi-token queries must land EVERY token; a single matching word is not
    # enough ("dat structurs" must not tie with "Big Data Analytics Tools").
    exact_all = bool(qtokens) and all(any(q == t for t in ntokens) for q in qtokens)
    prefix_all = bool(qtokens) and all(any(t.startswith(q) for t in ntokens) for q in qtokens)
    if exact_all:
        best = max(best, 600)
    elif len(qtokens) == 1 and any(any(t.startswith(q) for t in ntokens) for q in qtokens):
        best = max(best, 550)
    if " ".join(qtokens) in " ".join(ntokens):
        best = max(best, 500)
    if prefix_all:
        best = max(best, 450)

    # typo arm: every query token must land within its own length-scaled cap
    distances = []
    for q in qtokens:
        hits = []
        for t in ntokens:
            cap = max(1, max(len(q), len(t)) // 4)
            d = _lev(q, t, cap)
            if d <= cap:
                hits.append(d)
        if not hits:
            distances = []
            break
        distances.append(min(hits))
    if distances:
        best = max(best, 400 - 50 * max(distances))
    return best


def rank(entries, query, limit=20):
    """Catalog rows sorted by relevance; each returned row gains "score"."""
    qtokens = _tokens(query)
    if not qtokens:
        return []
    qcode = _code(query)
    scored = []
    for e in entries or []:
        s = _score(e, qcode, qtokens)
        if s > 0:
            row = dict(e)
            row["score"] = s
            scored.append(row)
    scored.sort(key=lambda r: (-r["score"], (r.get("name") or "").lower()))
    return scored[:limit]
