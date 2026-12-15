"""Helper service — the only module the web layer calls.

Payloads live in the SQLite `helper_cache` table (migration 21). Reads reuse
app.db._read (it closes the connection only when it opened one); writes run
inside app.db.transaction, so a background thread with no Flask context still
gets a valid connection. Every network fetch happens in a daemon thread behind
a per-key non-blocking lock: a second request returns the cached or pending
state immediately instead of queueing another fetch.

Cache identity is the course code when there is one, else `<semester>|<name>`.
Subject identity is deliberately NOT part of the key (a code is unique per
programme); the semester is passed through everywhere so a code-less subject
lands on the same key from the prewarm and from the detail page.
"""
import io
import json
import logging
import queue
import re
import threading
import time
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote

from .. import metrics
from ..db import _read, group_id, group_subjects, transaction
from ..logging_setup import log_with_kv
from . import dspace, http, thehelpers
from .base import title_case
from .search import rank

log = logging.getLogger("onesrm.helper")

CATALOG_KEY = "catalog:thehelpers"
CATALOG_TTL = 7 * 86400
CATALOG_RETRY_TTL = 3600     # a partial build retries in an hour, not next week
SUBJECT_TTL = 3 * 86400
ERROR_TTL = 5 * 60           # an upstream failure is retried in minutes
SOURCES = ("dspace", "thehelpers")
BUNDLE_LIMIT = 120           # a subject's whole file set is ~90; stop there
ZIP_WORKERS = 8              # downloads in flight while the zip is written
ZIP_QUEUE = 32               # chunks buffered between the pump and the client
MAX_DOWNLOAD = 64 * 1024 * 1024
_UNSAFE = re.compile(r"[^\w\-. ()]+")
_ADAPTERS = {"dspace": dspace, "thehelpers": thehelpers}
_PENDING = {"status": "pending", "error": "", "fetched_at": 0, "groups": []}

_locks = {}
_locks_guard = threading.Lock()


def _now():
    return int(time.time())


def _slug(value):
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-") or "unknown"


def _subject_id(subject):
    code = (subject.get("code") or "").strip().upper()
    if code not in ("", "-"):
        return code
    return f"{subject.get('semester')}|{_slug(subject.get('name'))}"


def _key(source, subject):
    # v2 adds the resolved `direct` URL to every item. Payloads written before
    # it are useless (rows would fall back to the source page and the zip would
    # have nothing to pack), so the version sits in the key and they age out.
    return f"v2:subject:{source}:{_subject_id(subject)}"


def _load(key):
    """(payload, cached_at) or (None, 0). A missing table is not fatal."""
    try:
        row = _read("SELECT data, fetched_at FROM helper_cache WHERE key=?",
                    (key,), one=True)
    except Exception as e:
        log.warning("helper cache read failed: %s", e)
        return None, 0
    if not row:
        return None, 0
    try:
        payload = json.loads(row["data"])
    except (TypeError, ValueError):
        return None, 0
    fetched = row["fetched_at"]
    return (payload, int(fetched or 0)) if isinstance(payload, dict) else (None, 0)


def _store(key, payload):
    cached_at = int(payload.get("fetched_at") or _now())
    try:
        with transaction() as c:
            c.execute("INSERT INTO helper_cache(key,data,fetched_at) VALUES(?,?,?) "
                      "ON CONFLICT(key) DO UPDATE SET data=excluded.data, "
                      "fetched_at=excluded.fetched_at",
                      (key, json.dumps(payload), cached_at))
    except Exception as e:
        log.warning("helper cache write failed: %s", e)


def _stale(cached_at, ttl):
    return _now() - int(cached_at) > ttl


def _lock_for(key):
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _release(key, lock):
    """Release and drop an idle lock; a held lock is left for its owner.

    A tiny race can hand two threads one extra fetch; the dedupe is
    best-effort (the cache write is idempotent), while the unbounded dict this
    replaces was a permanent leak.
    """
    lock.release()
    with _locks_guard:
        if _locks.get(key) is lock and not lock.locked():
            _locks.pop(key, None)


def _run_in_thread(fn):
    threading.Thread(target=fn, daemon=True).start()


def _current_app():
    try:
        from flask import current_app, has_app_context
        return current_app._get_current_object() if has_app_context() else None
    except Exception:
        return None


def _spawn(key, fn, app=None):
    """Start fn once per key; False when another thread already owns it."""
    lock = _lock_for(key)
    if not lock.acquire(blocking=False):
        return False

    def run():
        try:
            if app is not None:
                with app.app_context():   # daemon threads have no request context
                    fn()
            else:
                fn()
        except Exception as e:
            log.warning("helper background fetch failed: %s", e)
        finally:
            _release(key, lock)

    try:
        _run_in_thread(run)
    except Exception:          # thread creation failed: never leak the lock
        _release(key, lock)
        raise
    return True


def _guarded(key, fn):
    """Run fn inline if no other thread holds the key (prewarm's own thread)."""
    lock = _lock_for(key)
    if not lock.acquire(blocking=False):
        return
    try:
        fn()
    finally:
        _release(key, lock)


def _catalog_ttl(payload):
    return CATALOG_RETRY_TTL if (payload or {}).get("partial") else CATALOG_TTL


def _refresh_catalog():
    payload = thehelpers.build_catalog()
    # An all-sources-down build returns no subjects; caching that would hide the
    # tab for a week, so leave the key pending and let the next kick retry.
    if isinstance(payload, dict) and payload.get("subjects"):
        _store(CATALOG_KEY, payload)
    else:
        log.warning("helper catalog build returned no subjects — not cached")


def _lookup(source, subject):
    if source == "thehelpers" and not subject.get("href"):
        entry = find_subject(subject.get("code", ""), subject.get("name", ""),
                             subject.get("semester"))
        if entry is None and catalog() is None:
            # The catalog is still building, so this subject has no href yet.
            # None = "not fetchable yet": caching an empty here would stick for
            # SUBJECT_TTL and hide the real answer long after the catalog lands.
            return None
        return thehelpers.lookup(subject, entry=entry)
    return _ADAPTERS[source].lookup(subject)


def _error_payload():
    return {"status": "error", "error": "Helper source is not responding",
            "fetched_at": _now(), "groups": []}


def _attach_direct(payload, source):
    """Resolve each item to its real file URL once, at fetch time.

    Every source links a viewer page, so a click would otherwise pay an extra
    round trip (~1.4 s). Resolving here makes open, save and zip instant and
    lets the zip skip a second pass. A page with no file link leaves `direct`
    empty and the card falls back to the viewer URL.
    """
    adapter = _ADAPTERS.get(source)
    items = [i for g in payload.get("groups") or []
             for i in g.get("items") or [] if i.get("url")]
    if not adapter or not items:
        return

    def one(i):
        try:
            return adapter.direct(i["url"]) or ""
        except Exception:
            return ""

    with ThreadPoolExecutor(max_workers=12) as ex:
        for i, direct in zip(items, ex.map(one, items)):
            i["direct"] = direct


def _fetch_subject(source, subject):
    key = _key(source, subject)
    try:
        payload = _lookup(source, subject)
    except Exception as e:
        # an outage (5xx/DNS/timeout) and a client-side 4xx are different
        # incidents; the URL and the origin's own error text are not logged
        log_with_kv(log, logging.WARNING, "helper fetch failed", source=source,
                    stage=getattr(e, "stage", "internal"),
                    http=getattr(e, "status", 0), error=type(e).__name__)
        payload = _error_payload()
    if payload is None:
        return                    # dependency not ready — leave the key pending
    payload["source"] = source
    if payload.get("status") == "ok":
        _attach_direct(payload, source)
    if payload.get("status") == "error":
        # A failed REFRESH must not destroy a usable cached answer. Keep it and
        # let the next visit retry; only a first-ever failure is stored (with
        # the short ERROR_TTL) so a dead source is not hit on every reload.
        previous, _cached_at = _load(key)
        if previous is not None and previous.get("status") in ("ok", "empty"):
            return
    payload.setdefault("fetched_at", _now())
    _store(key, payload)


def _group_semester(gid):
    try:
        row = _read("SELECT semester FROM timetable_groups WHERE id=?", (gid,), one=True)
        return int(row["semester"]) if row and row["semester"] is not None else None
    except Exception:
        return None


def _prewarm(group_key):
    """At most 10 subjects of this timetable group that miss any cache."""
    gid = group_id(group_key)
    if not gid:
        return
    semester = _group_semester(gid)
    warmed = 0
    for row in group_subjects(gid):
        subject = {"code": row["code"] or "", "name": row["name"] or "",
                   "semester": semester, "href": None}
        entry = find_subject(subject["code"], subject["name"], semester)
        if entry is not None:
            subject["href"] = entry.get("href")
            if subject["semester"] is None and isinstance(entry.get("semester"), int):
                subject["semester"] = entry["semester"]
        for source in SOURCES:
            if source == "thehelpers" and not subject["href"]:
                continue      # catalog has not resolved it yet; a later kick retries
            key = _key(source, subject)
            if _load(key)[0] is not None:
                continue
            _guarded(key, lambda s=source, sub=dict(subject): _fetch_subject(s, sub))
        warmed += 1
        if warmed >= 10:
            break


def catalog():
    payload, _cached_at = _load(CATALOG_KEY)
    if isinstance(payload, dict) and isinstance(payload.get("subjects"), list):
        return dict(payload)
    return None


def catalog_pending():
    payload, cached_at = _load(CATALOG_KEY)
    return payload is None or _stale(cached_at, _catalog_ttl(payload))


def search(q, limit=20):
    cat = catalog()
    return rank(cat["subjects"], q, limit) if cat else []


def find_subject(code="", name="", semester=None):
    """Exact code first (semester breaks ties), else the normalised name."""
    cat = catalog()
    if not cat:
        return None
    code = (code or "").strip().upper()
    if code not in ("", "-"):
        hits = [e for e in cat["subjects"] if (e.get("code") or "").upper() == code]
        if hits:
            if semester is not None:
                for entry in hits:
                    if entry.get("semester") == semester:
                        return dict(entry)
            return dict(hits[0])
    if not (name or "").strip():
        return None
    want = _slug(name)
    hits = [e for e in cat["subjects"] if _slug(e.get("name")) == want]
    if not hits:
        return None
    if semester is not None:
        for entry in hits:
            if entry.get("semester") == semester:
                return dict(entry)
    return dict(hits[0])


def subject_payloads(subject, *, kick=True, kick_stale=True):
    """One source dict per adapter, in [dspace, thehelpers] order.

    `kick_stale=False` is for the poll endpoint: it may start a FIRST fetch
    (missing key) but never a refresh, so a dead source is not retried every
    2.5 s by an open page.
    """
    app = _current_app() if kick else None
    out = []
    for source in SOURCES:
        key = _key(source, subject)
        payload, cached_at = _load(key)
        if payload is None:
            pending = dict(_PENDING)
            pending["source"] = source
            out.append(pending)
            if kick:
                _spawn(key, lambda s=source, sub=dict(subject): _fetch_subject(s, sub), app)
            continue
        entry = dict(payload)
        entry["source"] = source
        ttl = ERROR_TTL if entry.get("status") == "error" else SUBJECT_TTL
        entry["stale"] = _stale(cached_at, ttl)
        if entry["stale"] and kick and kick_stale:
            _spawn(key, lambda s=source, sub=dict(subject): _fetch_subject(s, sub), app)
        out.append(entry)
    return out


def source_status(subject):
    """ready only when every source has a FRESH payload (stale means polling)."""
    for source in SOURCES:
        payload, cached_at = _load(_key(source, subject))
        if payload is None:
            return {"ready": False}
        ttl = ERROR_TTL if payload.get("status") == "error" else SUBJECT_TTL
        if _stale(cached_at, ttl):
            return {"ready": False}
    return {"ready": True}


def _filename(title, url, kind):
    """A safe zip member name carrying the real extension."""
    base = _UNSAFE.sub("", (title or "").strip()).strip() or "file"
    ext = (kind or "").strip().lower().lstrip(".")
    if not ext:
        tail = unquote((url or "").rsplit("/", 1)[-1])
        ext = tail.rsplit(".", 1)[-1].lower() if "." in tail else "bin"
    ext = re.sub(r"[^a-z0-9]", "", ext)[:6] or "bin"
    if not base.lower().endswith("." + ext):
        base = f"{base}.{ext}"
    return base[:120]


def bundle(subject, source=None, group_key=None, limit=BUNDLE_LIMIT, stale=None):
    """[(member_name, url)] for one card of a subject, ready to zip.

    Reads the `direct` URL attached at fetch time, so building an archive costs
    no extra requests. `source` and `group_key` narrow it to one card: a whole
    subject measured ~297 MB, one card is 1-60 MB.

    `stale`, when given a list, receives every source whose payload was past its
    TTL and still contributed a member: an archive built out of an expired cache
    must not report itself as fresh.
    """
    out, seen = [], set()
    for payload in subject_payloads(subject, kick=False):
        src = payload.get("source") or ""
        if source and src != source:
            continue
        for g in payload.get("groups") or []:
            if group_key and g.get("key") != group_key:
                continue
            for i in g.get("items") or []:
                url = (i.get("direct") or "").strip()
                if not url:
                    continue        # no direct link — the zip would carry HTML
                label = " ".join(x for x in ((title_case(i.get("title"))) or "",
                                             (i.get("meta") or "").strip()) if x)
                name = _filename(label, url, i.get("kind"))
                stem, _dot, ext = name.rpartition(".")
                n = 2
                while name.lower() in seen:     # two papers can share a title
                    name = f"{stem} ({n}).{ext}"
                    n += 1
                seen.add(name.lower())
                out.append((name, url))
                if stale is not None and payload.get("stale") and src not in stale:
                    stale.append(src)
                if len(out) >= limit:
                    return out
    return out


def file_name(item):
    """The download name for one item: title + session + real extension."""
    label = " ".join(x for x in ((title_case(item.get("title"))) or "",
                                 (item.get("meta") or "").strip()) if x)
    return _filename(label, item.get("direct") or item.get("url"), item.get("kind"))


def item_at(subject, source, group_key, index):
    """The single item a card row points at, or None."""
    for payload in subject_payloads(subject, kick=False):
        if (payload.get("source") or "") != source:
            continue
        for g in payload.get("groups") or []:
            if (g.get("key") or "") != group_key:
                continue
            items = g.get("items") or []
            if 0 <= index < len(items):
                return items[index]
    return None


class ZipJob:
    """One archive's shared state: cancellation, counters, terminal signal.

    The WSGI server closes the response when the client goes away, and that
    close is wired to `cancel()`. Three things then have to hold, and each one
    has a trap: no NEW download may start (checked before every submit), a
    producer blocked on a FULL queue must be released (`put` gives up, where a
    plain Queue.put parked the thread forever), and a worker already blocked
    upstream can only unwind on its own — the pump therefore joins its
    executor before it signals, bounded by the same 45 s fetch timeout the
    download always had.
    """

    def __init__(self, source=None, stale=False):
        # `source` is a CLOSED three-value vocabulary: the two providers, or
        # "all" when the archive spans both. prometheus_client allows one label
        # set per metric name, so the label is always present and this is the
        # only value ever invented; a host, URL or filename never becomes one.
        self.source = source if source in SOURCES else "all"
        # `cache` says whether any contributing payload was past its TTL: the
        # member URLs then came from an expired cache, which is the difference
        # between "the origin dropped files" and "we cached dead links".
        self.stale = bool(stale)
        self.q = queue.Queue(maxsize=ZIP_QUEUE)
        self.cancelled = threading.Event()
        self.done = threading.Event()   # the pump thread has exited
        self.planned = 0                # members the pump took responsibility for
        self.wrote = 0                  # members written into the archive
        self.skipped = 0                # members whose download 404'd or raised
        self._outcome = None            # frozen by finish()
        self._signalled = False
        self._lock = threading.Lock()

    def cancel(self):
        self.cancelled.set()

    def put(self, chunk):
        """Queue one chunk; False once the client is gone.

        The bounded queue is the memory bound, so the producer MUST block while
        the reader is behind — and must stop blocking the moment the reader
        stops existing. That is the whole difference between a cancelled
        archive and a thread parked in Queue.put until the process restarts.
        """
        while not self.cancelled.is_set():
            try:
                self.q.put(chunk, timeout=0.2)
                return True
            except queue.Full:
                pass
        return False

    def _classify(self):
        if self.cancelled.is_set():
            return "cancelled"
        if not self.planned:
            return "empty"
        if self.wrote == self.planned:
            return "full"
        return "partial" if self.wrote else "failed"

    def outcome(self):
        """The class this archive ends with, frozen as soon as it is signalled.

        Freezing matters: the response's own close fires `cancel()` a moment
        after the last chunk, and an archive that WAS delivered in full must not
        be re-labelled cancelled by its own successful teardown.
        """
        return self._outcome or self._classify()

    def finish(self):
        """Emit this archive's ONE terminal signal: counts and a class, no names.

        No URL, filename, query string or upstream message reaches the labels or
        the log line — a Drive link carries the file id in its query and a
        DSpace path carries the handle, so the counts are the only safe detail.
        """
        with self._lock:
            if self._signalled:
                return
            self._outcome = self._classify()
            self._signalled = True
        cls = self._outcome
        labels = {"source": self.source,
                  "cache": "stale" if self.stale else "fresh"}
        metrics.inc("onesrm_helper_zip_total", outcome=cls, **labels)
        log_with_kv(log, logging.INFO, "helper zip finished", outcome=cls,
                    members=self.planned, written=self.wrote,
                    skipped=self.skipped, **labels)


class _Sink(io.RawIOBase):
    """Write-only sink zipfile can stream into (it never seeks)."""

    def __init__(self, job):
        self._job = job

    def writable(self):
        return True

    def write(self, b):
        # Discarding AFTER a cancel is deliberate: the reader is gone, the
        # archive can never be read, and letting zipfile finish its central
        # directory is what lets the pump exit instead of raising mid-write.
        self._job.put(bytes(b))
        return len(b)


def _member(item):
    """Download one member. The URL never reaches the log: a Drive link carries
    the file id in its query string and a DSpace path carries the handle."""
    name, url = item
    try:
        return name, http.fetch(url, binary=True, timeout=45,
                                max_bytes=MAX_DOWNLOAD)
    except Exception as e:
        log.debug("helper zip member failed: %s", type(e).__name__)
        return name, None


def _pump(entries, job):
    """Fill the queue with one zip, writing members in submission order."""
    try:
        it = iter(entries)
        with ThreadPoolExecutor(max_workers=ZIP_WORKERS) as ex:
            window = deque()
            for _ in range(ZIP_WORKERS):
                if job.cancelled.is_set():
                    break
                nxt = next(it, None)
                if not nxt:
                    break
                job.planned += 1
                window.append(ex.submit(_member, nxt))
            with zipfile.ZipFile(_Sink(job), "w", zipfile.ZIP_STORED) as z:
                while window and not job.cancelled.is_set():
                    name, data = window.popleft().result()
                    if job.cancelled.is_set():
                        break            # the client left: launch nothing more
                    nxt = next(it, None)
                    if nxt:
                        job.planned += 1
                        window.append(ex.submit(_member, nxt))
                    if data:
                        z.writestr(name, data)
                        job.wrote += 1
                    else:
                        job.skipped += 1
    except Exception as e:
        log.warning("helper zip failed: %s", type(e).__name__)
    finally:
        job.put(None)      # releases the reader; instant once cancelled
        job.finish()       # exactly one terminal signal, on every path
        job.done.set()


def zip_iter(entries, job):
    """Start the archive producer and return its byte iterator.

    Streamed, not buffered: a 90-file subject is tens of MB and the box is
    small. ZIP_STORED because PDFs are already compressed — deflating them
    burns CPU for ~2% and makes the wait worse. Eight downloads run ahead of
    the writer so a slow origin (DSpace answers at ~20 KB/s) does not serialise
    the whole archive; writes stay in submission order for a stable member list.

    The pump is already running when this returns, so an archive the client
    abandons before the first byte still ends with one terminal signal. Closing
    the iterator (the WSGI layer does that on disconnect) sets `cancelled`.
    """
    threading.Thread(target=_pump, args=(entries, job), daemon=True).start()
    return _chunks(job)


def _chunks(job):
    try:
        yield from iter(job.q.get, None)     # None is the pump's sentinel
    except GeneratorExit:
        # The reader abandoned the archive (the WSGI layer closes the iterator
        # on disconnect). Falling off the end normally is NOT a cancel.
        job.cancel()
        raise


def kick(netid, group_key):
    """Request-path safe: only starts daemon threads, never fetches inline."""
    app = _current_app()
    if catalog_pending():
        _spawn(CATALOG_KEY, _refresh_catalog, app)
    if group_key:
        _spawn("prewarm", lambda: _prewarm(group_key), app)


def status(catalog_only=False):
    payload, cached_at = _load(CATALOG_KEY)
    out = {"catalog": payload is not None and not _stale(cached_at, _catalog_ttl(payload)),
           "subject": False}
    if not catalog_only:
        try:
            out["subject"] = bool(_read(
                "SELECT 1 FROM helper_cache WHERE key LIKE 'subject:%' LIMIT 1",
                (), one=True))
        except Exception:
            out["subject"] = False
    return out
