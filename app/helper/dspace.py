"""SRM DSpace (JSPUI) adapter — one simple-search request per subject.

Ported from the proven dsr.py parsers: the "Item hits" table row is
(date, linked title, authors text). Item pages are deliberately NOT fetched
(measured ~10x slower); the handle URL is the deliverable.
"""
import html as _html
import logging
import re
import time
from urllib.parse import urlencode

from . import http
from .base import group, item, result

BASE = "http://dspace.srmist.edu.in"
MAX_ROWS = 12

log = logging.getLogger("onesrm.helper")

_ROW_RE = re.compile(
    r'<td headers="t1"[^>]*>(.*?)</td>\s*'
    r'<td headers="t2"[^>]*>(.*?)</td>\s*'
    r'<td headers="t3"[^>]*>(.*?)</td>', re.S)
_LINK_RE = re.compile(r'<a href="(/handle/[^"]+)"[^>]*>(.*?)</a>', re.S)


def _text(fragment):
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", "", fragment or ""))).strip()


def _words(term):
    """Unicode-aware tokens (a name like 'naïve' must still produce a filter)."""
    return [w for w in re.findall(r"[^\W_]+", (term or "").lower()) if len(w) > 2]


def lookup(subject):
    """Question-paper hits for a subject code (preferred) or name."""
    subject = subject or {}
    code = (subject.get("code") or "").strip()
    is_code = code not in ("", "-")
    term = code if is_code else (subject.get("name") or "").strip()
    if not term:
        return result("empty")

    url = BASE + "/simple-search?" + urlencode({"query": term})
    try:
        page = http.fetch(url, referer=BASE + "/")
    except http.HelperError:
        return result("error", error="DSpace did not answer")
    if page is None:
        return result("error", error="DSpace did not answer")

    hits, malformed = [], 0
    words = [] if is_code else _words(term)
    if not is_code and term.strip() and not words:
        # A non-empty name with no usable token cannot be verified; admitting
        # every row here would attach another subject's papers to this one.
        return result("empty", fetched_at=int(time.time()))
    rows = _ROW_RE.findall(page)[:MAX_ROWS]
    for date, title_html, authors_html in rows:
        link = _LINK_RE.search(title_html)
        if not link:
            malformed += 1
            continue
        handle, title = link.group(1), _text(link.group(2))
        authors = _text(authors_html)
        if is_code:
            hay = (title + " " + authors).lower()
            if code.lower() not in hay:
                continue
        else:
            hay = title.lower()
            if not all(w in hay for w in words):
                continue
        hits.append(item(title, BASE + handle, _text(date), ""))

    if hits:
        return result("ok", [group("papers", "Question papers", hits)],
                      fetched_at=int(time.time()))
    # Decode entities before looking for the "no results" sentence: DSpace
    # renders it with &nbsp; and the raw substring check read that as an outage.
    plain = re.sub(r"\s+", " ", _html.unescape(page))
    if rows or "Search produced no results" in plain:
        if malformed:
            return result("error", error="DSpace did not answer")
        return result("empty", fetched_at=int(time.time()))
    return result("error", error="DSpace did not answer")
