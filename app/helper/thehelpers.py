"""THE HELPER (thehelpers.tech) adapter.

Flow ported from the proven tcg.py grabber: semester listing -> server-rendered
subject cards -> Next.js flight payload (`resource`) -> folder expansion one
level at a time. Tests patch app.helper.http.fetch, so every call goes through
the module attribute rather than a bound import.
"""
import html as _html
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urlparse

from ..logging_setup import log_with_kv
from . import http
from .base import group, item, result

BASE = "https://thehelpers.tech"
MAX_FOLDER_FETCHES = 80
MAX_DEPTH = 2
WORKERS = 6

log = logging.getLogger("onesrm.helper")

_ROW_RE = re.compile(
    r'<a[^>]*class="[^"]*subject-row[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_NAME_RE = re.compile(r"<b>(.*?)</b>", re.S)
_CODE_RE = re.compile(r'<span class="subject-code">(.*?)</span>', re.S)
# the flight payload renders a document as {"href": "...", "children": ["name", ...]}
_CHILD_RE = re.compile(
    r'"href":"(/(?:file|folder)-viewer\?document=v1\.[^"]+)","children":\["([^"]*)"', re.S)
_TOKEN_RE = re.compile(r"/(?:file|folder)-viewer\?document=v1\.[A-Za-z0-9_.-]+")

_CATEGORIES = (("pyqs", "PYQs"), ("notes", "Notes"),
               ("examStrategies", "Exam strategies"))


_JS_ESC = re.compile(r"\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})|\\(.)", re.S)
_JS_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
              "/": "/", "\\": "\\", '"': '"', "'": "'"}


def _js_unescape(text):
    """Decode the flight payload's JS escapes WITHOUT corrupting literal UTF-8.

    `bytes(...).decode("unicode_escape")` was applied to already-decoded text,
    which turned 'Café' into 'CafÃ©'. Only real escape sequences are rewritten.
    """
    def repl(m):
        if m.group(1):
            return chr(int(m.group(1), 16))
        if m.group(2):
            return chr(int(m.group(2), 16))
        return _JS_SIMPLE.get(m.group(3), m.group(3))
    return _JS_ESC.sub(repl, text)


def rsc(html):
    """Concatenate the Next.js flight payload chunks into one string."""
    parts = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S)
    return "".join(_js_unescape(p) for p in parts)


def obj_at(payload, key):
    """Return the parsed `"key":{...}` object from a flight payload, or None."""
    i = payload.find('"%s":{' % key)
    if i < 0:
        return None
    j = payload.find("{", i)
    depth, esc, instr = 0, False, False
    for k in range(j, len(payload)):
        c = payload[k]
        if esc:
            esc = False
            continue
        if c == "\\":
            esc = True
            continue
        if c == '"':
            instr = not instr
            continue
        if instr:
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(payload[j:k + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _text(fragment):
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", "", fragment or ""))).strip()


_ALLOWED_HOSTS = {"thehelpers.tech", "www.thehelpers.tech", "files.thehelpers.tech"}


def _abs(url):
    """Resolve a payload href, refusing any host that is not THE HELPER's.

    An absolute URL comes from the site's own payload/catalog; accepting an
    arbitrary host would make a poisoned catalog row a server-side fetcher.
    """
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("/"):
        return BASE + url
    if url.startswith("http://") or url.startswith("https://"):
        return url if (urlparse(url).hostname or "") in _ALLOWED_HOSTS else ""
    return BASE + "/" + url


def _title(name):
    """A file/folder display name; never echo an unresolved v1. token."""
    s = _text(name)
    if not s or s.startswith("v1.") or (len(s) > 90 and re.fullmatch(r"[\w.-]+", s)):
        return "Untitled"
    return s


def _kind(name):
    ext = (name or "").rsplit(".", 1)[-1].lower() if "." in (name or "") else ""
    return ext if ext.isalnum() and len(ext) <= 6 else ""


def parse_listing(html, semester):
    """Every subject card on one semester page: code, name, href."""
    out, seen = [], set()
    for href, body in _ROW_RE.findall(html):
        if href in seen:
            continue
        seen.add(href)
        m = _NAME_RE.search(body)
        name = _text(m.group(1)) if m else unquote(href.rsplit("/", 1)[-1])
        c = _CODE_RE.search(body)
        out.append({"code": _text(c.group(1)) if c else "",
                    "name": name, "semester": semester, "href": href})
    return out


def _listing(url, semester):
    """One listing page: [] when it is genuinely empty, None when it failed."""
    try:
        page = http.fetch(url, referer=BASE + "/")
    except Exception as e:
        # source/stage/status only: the listing URL names a semester path and
        # the origin's error text can echo the request
        log_with_kv(log, logging.WARNING, "helper listing failed", source="thehelpers",
                    stage=getattr(e, "stage", "internal"), http=getattr(e, "status", 0),
                    error=type(e).__name__)
        return None
    return parse_listing(page, semester) if page else []


def _semesters():
    """(semester numbers, has_electives, discovery_failed)."""
    try:
        page = http.fetch(BASE + "/semesters", referer=BASE + "/")
    except Exception as e:
        log_with_kv(log, logging.WARNING, "helper semester discovery failed", source="thehelpers",
                    stage=getattr(e, "stage", "internal"), http=getattr(e, "status", 0),
                    error=type(e).__name__)
        return [], False, True
    if not page:
        return [], False, True
    sems = sorted({int(n) for n in re.findall(r"/semesters/(\d+)\?browse=1", page)})
    return sems, "/electives" in page, False


def build_catalog():
    """All subjects, one request per semester plus the electives page.

    `partial` is True when any listing (or the discovery page) failed: the
    service then stores the build with a one-hour TTL instead of a week, so the
    missing subjects come back on the next pass.
    """
    subjects = []
    partial = False
    sems, has_electives, discovery_failed = _semesters()
    partial = partial or discovery_failed
    for sem in sems:
        rows = _listing(f"{BASE}/semesters/{sem}?browse=1", sem)
        if rows is None:
            partial = True
        else:
            subjects.extend(rows)
    if has_electives:
        rows = _listing(BASE + "/electives", "electives")
        if rows is None:
            partial = True
        else:
            subjects.extend(rows)
    # The electives page repeats rows the semester pages already list (it names
    # every offering semester). One row per subject href keeps search results
    # from showing the same subject twice; the first (semester) row wins.
    seen, unique = set(), []
    for subj in subjects:
        key = subj.get("href") or (subj.get("name"), subj.get("semester"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(subj)
    return {"fetched_at": int(time.time()), "subjects": unique, "partial": partial}


def _folder_children(url):
    """Child (href, name) pairs; [] for a gone folder, None when the fetch died."""
    try:
        page = http.fetch(url, referer=BASE + "/")
    except Exception as e:
        log_with_kv(log, logging.WARNING, "helper folder failed", source="thehelpers",
                    stage=getattr(e, "stage", "internal"), http=getattr(e, "status", 0),
                    error=type(e).__name__)
        return None
    if not page:
        return []
    payload = rsc(page)
    pairs = _CHILD_RE.findall(payload)
    if pairs:
        return pairs
    return [(href, "") for href in dict.fromkeys(_TOKEN_RE.findall(payload))]


def _expand(entries, budget):
    """(title, url, folder-chain) for every file, folders fetched in parallel.

    `budget` is shared across categories so a pathological subject cannot make
    more than MAX_FOLDER_FETCHES folder requests. Depth is capped at 2 levels.
    budget["fail"] counts folder fetches that died (the caller decides whether
    that means an outage or a partially-rendered subject).
    """
    files, queue = [], []
    for e in entries:
        url = _abs(e.get("url"))
        if not url:
            continue
        name = _title(e.get("name"))
        if "/folder-viewer" in url:
            queue.append((url, (name,)))
        else:
            files.append((name, url, ""))
    if not queue:
        return files

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        while queue and budget["n"] < MAX_FOLDER_FETCHES:
            room = MAX_FOLDER_FETCHES - budget["n"]
            batch, queue = queue[:room], queue[room:]
            budget["n"] += len(batch)
            pages = list(ex.map(_folder_children, [u for u, _chain in batch]))
            for (_url, chain), children in zip(batch, pages):
                if children is None:
                    budget["fail"] = budget.get("fail", 0) + 1
                    continue
                for href, child_name in children:
                    href = _abs(href)
                    label = _title(child_name)
                    if "/folder-viewer" in href:
                        if len(chain) < MAX_DEPTH:
                            queue.append((href, chain + (label,)))
                    else:
                        files.append((label, href, " / ".join(chain)))
    return files


_FILE_RE = re.compile(
    r'https://files\.thehelpers\.tech/(?!_share/)[^"\'\s]+?'
    r'\.(?:pdf|docx?|pptx?|xlsx?|zip|txt|png|jpe?g)', re.I)
# The viewer embeds a Drive copy too, with the ampersand escaped as \u0026.
_DRIVE_RE = re.compile(
    r'https://drive\.google\.com/uc\?export=download(?:&|\\u0026)id=([\w-]{10,})')


def direct(url):
    """The real file behind a /file-viewer page, or None.

    Rows link to the viewer, not the file. Prefer the CDN copy (the raw file);
    fall back to the Google Drive copy when the file only lives there.
    """
    if not (url or "").strip():
        return None
    try:
        page = http.fetch(url, referer=BASE + "/")
    except http.HelperError:
        return None
    m = _FILE_RE.search(page or "")
    if m:
        return m.group(0)
    m = _DRIVE_RE.search(page or "")
    return f"https://drive.google.com/uc?export=download&id={m.group(1)}" if m else None


def lookup(subject, entry=None):
    """Groups of PYQs/notes/strategies/syllabus for one subject."""
    subject = subject or {}
    href = (subject.get("href") or (entry or {}).get("href") or "").strip()
    semester = subject.get("semester")
    name = (subject.get("name") or "").strip()
    if not href and isinstance(semester, int) and name:
        href = f"/semesters/{semester}/subjects/{quote(name, safe='')}"
    if not href:
        return result("empty")

    try:
        page = http.fetch(_abs(href), referer=BASE + "/")
    except http.HelperError:
        return result("error", error="THE HELPER is not responding")
    if page is None:
        return result("empty")

    res = obj_at(rsc(page), "resource")
    if not isinstance(res, dict):
        return result("empty")

    budget = {"n": 0, "fail": 0}
    groups = []
    try:
        for key, label in _CATEGORIES:
            raw = res.get(key)
            if not isinstance(raw, list):
                continue          # malformed category value: ignore, never raise
            entries = [e for e in raw if isinstance(e, dict) and e.get("url")]
            if not entries:
                continue
            files = _expand(entries, budget)
            if files:
                groups.append(group(key, label, [
                    item(title, url, meta, _kind(title)) for title, url, meta in files]))
        syllabus = res.get("syllabus")
        if isinstance(syllabus, str) and syllabus.strip():
            url = _abs(syllabus)
            if url:
                groups.append(group("syllabus", "Syllabus", [
                    item("Syllabus", url, "", _kind(syllabus))]))
    except Exception as e:
        log.warning("helper thehelpers payload malformed: %s", e)
        return result("error", error="THE HELPER sent an unexpected page")
    if budget["fail"] and not groups:
        # A folder outage must not be cached as "this subject has nothing".
        return result("error", error="THE HELPER is not responding")
    if not groups:
        return result("empty", fetched_at=int(time.time()))
    return result("ok", groups, fetched_at=int(time.time()))
