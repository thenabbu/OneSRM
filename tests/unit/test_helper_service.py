#!/usr/bin/env python3
"""Helper service suite — cache TTLs, pending/refresh, kick and status.

Offline: no network, no real DB. The module's _load/_store helpers and both
adapters are monkeypatched, so this only proves the service's own logic.
Runner: standalone, exit non-zero on failure.
"""
import atexit
import io
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
TMP = tempfile.mkdtemp(prefix="osrm-helper-svc-")
os.environ["DATA_DIR"] = TMP
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

from unittest import mock  # noqa: E402

from app import metrics  # noqa: E402
from app.helper import service as S  # noqa: E402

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


SUB = {"code": "21CSC201J", "name": "Data Structures And Algorithm",
       "semester": 3, "href": "/semesters/3/subjects/Data%20Structures%20And%20Algorithm"}
OTHER = {"code": "21CSC205P", "name": "Database Management Systems",
         "semester": 4, "href": None}
CAT = {"fetched_at": S._now(), "subjects": [
    {"code": "21CSC201J", "name": "Data Structures And Algorithm", "semester": 3, "href": "/a"},
    {"code": "21CSC205P", "name": "Database Management Systems", "semester": 4, "href": "/c"},
    {"code": "21ECC303J", "name": "Digital Signal Analysis", "semester": 5, "href": "/d"},
    {"code": "", "name": "Data Structures And Algorithm", "semester": "electives", "href": "/z"},
]}
STORE = {}
THREADS = []
CALLS = []


def fake_load(key):
    return STORE.get(key, (None, 0))


def fake_store(key, payload):
    STORE[key] = (dict(payload), int(payload.get("fetched_at") or S._now()))


def fake_run(fn):
    THREADS.append(fn)


def reset():
    STORE.clear()
    THREADS.clear()
    CALLS.clear()
    S._locks.clear()


def patched(fn):
    """Run fn with the cache and thread spawner stubbed, locks reset first."""
    reset()
    with mock.patch.object(S, "_load", fake_load), \
         mock.patch.object(S, "_store", fake_store), \
         mock.patch.object(S, "_run_in_thread", fake_run):
        fn()


def payload(status="ok", groups=None):
    return {"status": status, "error": "", "fetched_at": S._now(), "groups": groups or []}


def ok_adapter(source):
    def fake(subject, entry=None):
        CALLS.append((source, subject.get("code") or subject.get("name")))
        return payload()
    return fake


def t_catalog_missing():
    def run():
        assert S.catalog() is None, S.catalog()
        assert S.catalog_pending() is True
        assert S.search("data") == []
    patched(run)


def t_catalog_fresh():
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now())
        assert S.catalog()["subjects"] == CAT["subjects"]
        assert S.catalog_pending() is False
    patched(run)


def t_catalog_stale():
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now() - S.CATALOG_TTL - 10)
        assert S.catalog_pending() is True
        assert S.catalog() is not None, "stale catalog still serves the page"
    patched(run)


def t_find_subject():
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now())
        assert S.find_subject(code="21csc201j")["href"] == "/a"
        assert S.find_subject(name="data-structures and algorithm!")["semester"] == 3
        assert S.find_subject(name="Data Structures And Algorithm",
                              semester="electives")["href"] == "/z"
        assert S.find_subject(code="nope", name="nothing here") is None
    patched(run)


def t_search_ranks_catalog():
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now())
        hits = S.search("dat structurs")
        assert hits and hits[0]["code"] == "21CSC201J", hits
        assert hits[0]["score"] > 0, hits[0]
    patched(run)


def t_missing_payloads_pending():
    def run():
        out = S.subject_payloads(SUB, kick=False)
        assert [p["source"] for p in out] == ["dspace", "thehelpers"], out
        for p in out:
            assert p["status"] == "pending" and p["error"] == "", p
            assert p["fetched_at"] == 0 and p["groups"] == [], p
    patched(run)


def t_fresh_payloads():
    def run():
        STORE[S._key("dspace", SUB)] = (payload(), S._now())
        STORE[S._key("thehelpers", SUB)] = (payload("empty"), S._now())
        out = S.subject_payloads(SUB, kick=False)
        assert [p["status"] for p in out] == ["ok", "empty"], out
        assert all(p["stale"] is False for p in out), out
    patched(run)


def t_stale_payloads_refresh():
    def run():
        old = S._now() - S.SUBJECT_TTL - 10
        for source in S.SOURCES:
            STORE[S._key(source, SUB)] = (payload(), old)
        out = S.subject_payloads(SUB)
        assert all(p["stale"] is True for p in out), out
        assert len(THREADS) == 2, f"one refresh per stale source, got {len(THREADS)}"
        with mock.patch.object(S.dspace, "lookup", ok_adapter("dspace")), \
             mock.patch.object(S.thehelpers, "lookup", ok_adapter("thehelpers")):
            for fn in THREADS:
                fn()
        assert sorted(c[0] for c in CALLS) == ["dspace", "thehelpers"], CALLS
        assert all(STORE[S._key(s, SUB)][1] > old for s in S.SOURCES)
        assert all(p["stale"] is False for p in S.subject_payloads(SUB, kick=False))
    patched(run)


def t_pending_dedupes():
    def run():
        S.subject_payloads(SUB)
        S.subject_payloads(SUB)
        assert len(THREADS) == 2, f"second call must not start another fetch: {len(THREADS)}"
    patched(run)


def t_source_status():
    def run():
        assert S.source_status(SUB) == {"ready": False}
        STORE[S._key("dspace", SUB)] = (payload(), S._now())
        assert S.source_status(SUB) == {"ready": False}
        STORE[S._key("thehelpers", SUB)] = (payload(), S._now())
        assert S.source_status(SUB) == {"ready": True}
    patched(run)


def t_kick_builds_catalog_and_prewarms():
    def run():
        rows = [{"code": "21CSC201J", "name": "Data Structures And Algorithm"},
                {"code": "21CSC205P", "name": "Database Management Systems"},
                {"code": "21ECC303J", "name": "Digital Signal Analysis"}]
        with mock.patch.object(S, "group_id", lambda key: 7), \
             mock.patch.object(S, "group_subjects", lambda gid: rows), \
             mock.patch.object(S.thehelpers, "build_catalog", lambda: dict(CAT)), \
             mock.patch.object(S.dspace, "lookup", ok_adapter("dspace")), \
             mock.patch.object(S.thehelpers, "lookup", ok_adapter("thehelpers")):
            S.kick("netid", "grp")
            assert len(THREADS) == 2, f"catalog + one prewarm thread: {len(THREADS)}"
            for fn in THREADS:
                fn()
        assert S.CATALOG_KEY in STORE, "kick must build and store the catalog"
        assert len(CALLS) == 6, f"3 subjects x 2 sources: {CALLS}"
        for row in rows:
            for source in S.SOURCES:
                key = S._key(source, {"code": row["code"], "name": row["name"]})
                assert key in STORE, key
    patched(run)


def t_prewarm_caps_at_ten():
    def run():
        rows = [{"code": f"21ZZZ{300 + i}J", "name": f"Subject {i}"} for i in range(15)]
        with mock.patch.object(S, "group_id", lambda key: 7), \
             mock.patch.object(S, "group_subjects", lambda gid: rows), \
             mock.patch.object(S.thehelpers, "build_catalog", lambda: dict(CAT)), \
             mock.patch.object(S.dspace, "lookup", ok_adapter("dspace")), \
             mock.patch.object(S.thehelpers, "lookup", ok_adapter("thehelpers")):
            S.kick("netid", "grp")       # catalog already cached by the store?
            for fn in THREADS:
                fn()
        # These rows have no catalog entry, so THE HELPER is deferred to a
        # later kick; only DSpace is warmed, still for at most 10 subjects.
        assert len(CALLS) == 10, f"at most 10 subjects x (dspace only): {CALLS}"
        assert all(c[0] == "dspace" for c in CALLS), CALLS
    patched(run)


def t_prewarm_skips_cached():
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now())
        STORE[S._key("dspace", {"code": "21CSC201J", "name": ""})] = (payload(), S._now())
        STORE[S._key("thehelpers", {"code": "21CSC201J", "name": ""})] = (payload(), S._now())
        rows = [{"code": "21CSC201J", "name": "Data Structures And Algorithm"},
                {"code": "21CSC205P", "name": "Database Management Systems"}]
        with mock.patch.object(S, "group_id", lambda key: 7), \
             mock.patch.object(S, "group_subjects", lambda gid: rows), \
             mock.patch.object(S.dspace, "lookup", ok_adapter("dspace")), \
             mock.patch.object(S.thehelpers, "lookup", ok_adapter("thehelpers")):
            S.kick("netid", "grp")
            for fn in THREADS:
                fn()
        codes = [c[1] for c in CALLS]
        assert "21CSC201J" not in codes, f"fully cached subject must be skipped: {CALLS}"
        assert codes.count("21CSC205P") == 2, CALLS
    patched(run)


def t_kick_skips_fresh_catalog():
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now())
        with mock.patch.object(S, "group_id", lambda key: None):
            S.kick("netid", "grp")
        assert len(THREADS) == 1, f"only the prewarm thread: {len(THREADS)}"
    patched(run)


def t_status():
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now())
        with mock.patch.object(S, "_read", lambda *a, **k: {"one": 1}):
            assert S.status() == {"catalog": True, "subject": True}
        assert S.status(catalog_only=True) == {"catalog": True, "subject": False}
        STORE[S.CATALOG_KEY] = (dict(CAT), S._now() - S.CATALOG_TTL - 10)
        assert S.status(catalog_only=True)["catalog"] is False
    patched(run)


def t_error_ttl_short():
    """An upstream error is retried in minutes, not after the 3-day TTL."""
    def run():
        key = S._key("dspace", SUB)
        STORE[key] = (payload("error"), S._now() - S.ERROR_TTL - 1)
        d = [p for p in S.subject_payloads(SUB, kick=False) if p["source"] == "dspace"][0]
        assert d["stale"] is True, d
        STORE[key] = (payload("error"), S._now() - 100)
        d = [p for p in S.subject_payloads(SUB, kick=False) if p["source"] == "dspace"][0]
        assert d["stale"] is False, d
    patched(run)


def t_failed_refresh_keeps_previous():
    """A dead source cannot destroy the last good payload."""
    def run():
        key = S._key("dspace", SUB)
        good = payload("ok", [{"key": "papers", "label": "Question papers",
                               "items": [{"title": "x", "url": "u"}]}])
        STORE[key] = (good, S._now() - S.SUBJECT_TTL - 10)

        def boom(subject, entry=None):
            raise RuntimeError("down")

        with mock.patch.object(S.dspace, "lookup", boom):
            S._fetch_subject("dspace", SUB)
        kept, _ = STORE[key]
        assert kept["status"] == "ok" and kept["groups"][0]["items"], kept
    patched(run)


def t_partial_catalog_retries_soon():
    """A partial catalog is retried in an hour, not after the 7-day TTL."""
    def run():
        STORE[S.CATALOG_KEY] = (dict(CAT, partial=True), S._now() - S.CATALOG_RETRY_TTL - 10)
        assert S.catalog_pending() is True
        STORE[S.CATALOG_KEY] = (dict(CAT, partial=True), S._now() - 60)
        assert S.catalog_pending() is False
    patched(run)


def t_normal_error_keeps_previous():
    """An adapter that RETURNS status=error must not overwrite a good payload."""
    def run():
        good = payload("ok", [{"key": "papers", "label": "Question papers",
                               "items": [{"title": "x", "url": "u"}]}])
        STORE[S._key("dspace", SUB)] = (good, S._now() - S.SUBJECT_TTL - 10)

        def broken(subject, entry=None):
            return payload("error")

        with mock.patch.object(S.dspace, "lookup", broken):
            S._fetch_subject("dspace", SUB)
        kept, _ = STORE[S._key("dspace", SUB)]
        assert kept["status"] == "ok" and kept["groups"], kept
    patched(run)


def t_poll_never_refreshes_stale():
    """kick_stale=False starts missing fetches only (poll endpoint)."""
    def run():
        old = S._now() - S.SUBJECT_TTL - 10
        for source in S.SOURCES:
            STORE[S._key(source, SUB)] = (payload(), old)
        S.subject_payloads(SUB, kick=True, kick_stale=False)
        assert THREADS == [], THREADS
        S.subject_payloads(SUB)
        assert len(THREADS) == 2, THREADS
    patched(run)


def t_source_status_requires_fresh():
    def run():
        old = S._now() - S.SUBJECT_TTL - 10
        for source in S.SOURCES:
            STORE[S._key(source, SUB)] = (payload(), old)
        assert S.source_status(SUB) == {"ready": False}
        for source in S.SOURCES:
            STORE[S._key(source, SUB)] = (payload(), S._now())
        assert S.source_status(SUB) == {"ready": True}
    patched(run)


def t_locks_are_dropped():
    def run():
        lock = S._lock_for("subject:dspace:Z")
        lock.acquire()
        S._release("subject:dspace:Z", lock)
        assert "subject:dspace:Z" not in S._locks
    patched(run)


def t_legacy_payload_is_ignored():
    """A pre-v2 payload has no `direct`, so rows would open the source page.

    The version lives in the cache key, so an old row can never be mistaken for
    a fresh one.
    """
    legacy = {"source": "dspace", "status": "ok", "fetched_at": 1, "stale": False,
              "groups": [{"key": "papers", "label": "P", "items": [
                  {"title": "t", "url": "http://ds/h/1", "meta": "", "kind": ""}]}]}
    STORE["subject:dspace:21CSC201J"] = (legacy, S._now())
    with mock.patch.object(S, "_current_app", lambda: None):
        payloads = S.subject_payloads({"code": "21CSC201J", "name": ""}, kick=False)
    dspace = [p for p in payloads if p["source"] == "dspace"][0]
    assert dspace["status"] == "pending", dspace
    assert not dspace.get("groups"), dspace


def t_bundle_resolves_and_dedupes():
    """Two files with one title must not collide inside the zip, and a payload
    past its TTL must be reported so the archive cannot call itself fresh."""
    payloads = [
        {"source": "dspace", "stale": True, "groups": [{"key": "papers", "label": "P", "items": [
            {"title": "21CSC201J", "url": "http://ds/h/1", "meta": "Jun-2025",
             "kind": "", "direct": "http://ds/bitstream/1/a.pdf"},
            {"title": "21CSC201J", "url": "http://ds/h/2", "meta": "May-2023",
             "kind": "", "direct": "http://ds/bitstream/2/b.pdf"},
            {"title": "no bitstream", "url": "http://ds/h/3", "meta": "",
             "kind": "", "direct": ""}]}]},
        {"source": "thehelpers", "groups": [{"key": "notes", "label": "N", "items": [
            {"title": "Unit 1", "url": "https://thehelpers.tech/file-viewer?document=v1.a",
             "meta": "", "kind": "", "direct": "https://files.thehelpers.tech/u1.pdf"}]}]},
    ]
    with mock.patch.object(S, "subject_payloads", lambda s, kick=False: payloads):
        stale = []
        out = S.bundle({"code": "21CSC201J"}, stale=stale)
    names = [n for n, _u in out]
    assert len(out) == 3, out
    assert len(set(names)) == 3, names          # the duplicate title got a suffix
    assert names[0] == "21CSC201J Jun-2025.pdf", names
    assert names[1] == "21CSC201J May-2023.pdf", names
    assert names[2] == "Unit 1.pdf", names
    assert stale == ["dspace"], stale           # only the expired payload, once
    # a fresh-only card must report nothing stale
    with mock.patch.object(S, "subject_payloads", lambda s, kick=False: payloads[1:]):
        fresh = []
        S.bundle({"code": "21CSC201J"}, stale=fresh)
    assert fresh == [], fresh

    # src= + group= narrow the archive to one card: a whole subject measured ~297 MB.
    with mock.patch.object(S, "subject_payloads", lambda s, kick=False: payloads):
        only = S.bundle({"code": "21CSC201J"}, source="dspace", group_key="papers")
    assert [n for n, _u in only] == ["21CSC201J Jun-2025.pdf",
                                     "21CSC201J May-2023.pdf"], only


def t_zip_iter_streams_a_valid_archive():
    """The sink + generator must produce a zip a real reader can open."""
    job = S.ZipJob()
    with mock.patch.object(S.http, "fetch",
                           lambda url, **k: {"http://x/a.pdf": b"%PDF-1.4 A"}.get(url)):
        data = b"".join(S.zip_iter([("a.pdf", "http://x/a.pdf"),
                                    ("missing.pdf", "http://x/none.pdf")], job))
        assert job.done.wait(5), "pump did not exit"
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert zf.namelist() == ["a.pdf"], zf.namelist()
    assert zf.read("a.pdf") == b"%PDF-1.4 A"
    assert zf.testzip() is None


def zip_counts():
    """Every (outcome, source, cache) series this suite emitted — exact counts."""
    seen = {}
    for outcome in ("full", "partial", "empty", "failed", "cancelled"):
        for source in ("all", "dspace", "thehelpers"):
            for cache in ("fresh", "stale"):
                n = metrics.get("onesrm_helper_zip_total", outcome=outcome,
                                source=source, cache=cache)
                if n:
                    seen[(outcome, source, cache)] = n
    return seen


def t_zip_classifies_full_partial_failed_empty():
    """One class per archive, from planned members vs actual writes, and the
    archive a real reader opens agrees with the class."""
    metrics.reset()
    good = {"http://x/a.pdf": b"%PDF-1.4 A", "http://x/b.pdf": b"%PDF-1.4 B"}

    def run(entries, source=None, stale=False):
        job = S.ZipJob(source, stale=stale)
        with mock.patch.object(S.http, "fetch", lambda url, **k: good.get(url)):
            data = b"".join(S.zip_iter(entries, job))
            assert job.done.wait(5), "pump did not exit"
        return job, data

    job, data = run([("a.pdf", "http://x/a.pdf"), ("b.pdf", "http://x/b.pdf")], "dspace")
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert zf.namelist() == ["a.pdf", "b.pdf"], zf.namelist()
    assert zf.read("b.pdf") == b"%PDF-1.4 B" and zf.testzip() is None
    assert (job.outcome(), job.planned, job.wrote, job.skipped) == ("full", 2, 2, 0), \
        (job.outcome(), job.planned, job.wrote, job.skipped)

    # partial: still a usable archive (200 + openable zip), one member missing
    job, data = run([("a.pdf", "http://x/a.pdf"), ("gone.pdf", "http://x/gone.pdf")])
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["a.pdf"]
    assert (job.outcome(), job.planned, job.wrote, job.skipped) == ("partial", 2, 1, 1), \
        (job.outcome(), job.planned, job.wrote, job.skipped)

    # failed: nothing written. The status went out before the first member
    # failed, so the CLASS carries the truth, not the HTTP code.
    job, data = run([("a.pdf", "http://x/no1.pdf"), ("b.pdf", "http://x/no2.pdf")])
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == []
    assert (job.outcome(), job.wrote, job.skipped) == ("failed", 0, 2), \
        (job.outcome(), job.wrote, job.skipped)

    # empty: nothing was ever planned (the route 404s before this point)
    job, _data = run([])
    assert (job.outcome(), job.planned) == ("empty", 0), (job.outcome(), job.planned)

    # an archive built from an expired payload says so, and is otherwise a
    # normal full result: the class measures members, the cache label explains
    # links that may have died since they were cached
    job, _data = run([("a.pdf", "http://x/a.pdf")], "thehelpers", stale=True)
    assert job.outcome() == "full", job.outcome()

    # 5 archives -> 5 signals, one bucket each, none double-counted
    assert zip_counts() == {("full", "dspace", "fresh"): 1,
                            ("partial", "all", "fresh"): 1,
                            ("failed", "all", "fresh"): 1,
                            ("empty", "all", "fresh"): 1,
                            ("full", "thehelpers", "stale"): 1}, zip_counts()


def t_zip_cancel_before_first_byte():
    """A response closed before the client reads anything must stop the archive
    instead of downloading the whole card into a queue nobody drains."""
    metrics.reset()
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow(url, **k):
        calls.append(url)
        started.set()
        release.wait(5)              # a worker blocked upstream, as DSpace does
        return b"%PDF-1.4 " + b"x" * 4096

    entries = [(f"f{i}.pdf", f"http://x/{i}.pdf") for i in range(40)]
    job = S.ZipJob("thehelpers")
    with mock.patch.object(S.http, "fetch", slow):
        it = S.zip_iter(entries, job)          # never iterated: client is gone
        assert started.wait(2), "no download ever started"
        job.cancel()                           # what call_on_close() calls
        release.set()
        assert job.done.wait(5), "pump did not exit after the cancel"
    assert len(calls) <= S.ZIP_WORKERS, f"work launched after the cancel: {len(calls)}"
    assert job.wrote == 0 and job.outcome() == "cancelled", (job.wrote, job.outcome())
    assert zip_counts() == {("cancelled", "thehelpers", "fresh"): 1}, zip_counts()
    del it


def t_zip_cancel_mid_stream():
    """After a few bytes the archive is a PREFIX, not a buffer: the pump stops
    at the close and the bytes already sent were never held in one piece."""
    metrics.reset()
    calls = []

    def body(url, **k):
        calls.append(url)
        return b"%PDF-1.4 " + b"y" * 16384

    entries = [(f"f{i}.pdf", f"http://x/{i}.pdf") for i in range(40)]
    job = S.ZipJob()
    with mock.patch.object(S.http, "fetch", body):
        it = S.zip_iter(entries, job)
        head = next(it)
        assert head[:2] == b"PK", head[:2]
        it.close()                              # the client hung up
        assert job.done.wait(5), "pump did not exit after the close"
    try:
        zipfile.ZipFile(io.BytesIO(head))
        raise AssertionError("one chunk opened as a zip — the archive was buffered")
    except zipfile.BadZipFile:
        pass
    assert job.wrote < 40 and job.outcome() == "cancelled", (job.wrote, job.outcome())
    assert len(calls) < 40, f"kept downloading after the close: {len(calls)}"
    assert zip_counts() == {("cancelled", "all", "fresh"): 1}, zip_counts()


def t_zip_cancel_with_full_queue():
    """THE regression: a full queue used to park the producer in Queue.put
    forever once the reader stopped — one leaked thread per abandoned zip."""
    metrics.reset()

    def body(url, **k):
        return b"%PDF-1.4 " + b"z" * (64 * 1024)

    entries = [(f"f{i}.pdf", f"http://x/{i}.pdf") for i in range(40)]
    job = S.ZipJob()
    with mock.patch.object(S.http, "fetch", body):
        it = S.zip_iter(entries, job)          # reader never drains
        deadline = time.time() + 10
        while not job.q.full() and time.time() < deadline:
            time.sleep(0.01)
        assert job.q.full(), "the queue never filled — the bound is not 32"
        assert not job.done.is_set(), "the producer should be blocked, not finished"
        job.cancel()
        assert job.done.wait(5), "producer wedged on a full queue after the cancel"
    assert job.q.qsize() <= S.ZIP_QUEUE, job.q.qsize()
    assert job.outcome() == "cancelled", job.outcome()
    assert zip_counts() == {("cancelled", "all", "fresh"): 1}, zip_counts()
    del it


def t_zip_member_errors_are_counted_not_named():
    """A timeout and a raised worker error are skipped members; neither the URL
    nor the exception message reaches the log (both embed the file path)."""
    metrics.reset()

    def boom(url, **k):
        if "slow" in url:
            raise TimeoutError(f"timed out reading {url}")
        raise S.http.HelperError(f"GET {url} failed: 500 Server Error")

    records = []

    class Cap(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage() + str(getattr(record, "kv", "")))

    h = Cap()
    S.log.addHandler(h)
    old = S.log.level
    S.log.setLevel(logging.DEBUG)
    try:
        job = S.ZipJob("dspace")
        with mock.patch.object(S.http, "fetch", boom):
            data = b"".join(S.zip_iter([("slow.pdf", "http://x/slow.pdf"),
                                        ("err.pdf", "http://x/err.pdf")], job))
            assert job.done.wait(5), "pump did not exit"
    finally:
        S.log.removeHandler(h)
        S.log.setLevel(old)
    assert (job.outcome(), job.planned, job.wrote, job.skipped) == ("failed", 2, 0, 2), \
        (job.outcome(), job.planned, job.wrote, job.skipped)
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == []
    text = " ".join(records)
    assert "http://x/" not in text, text
    assert "timed out" not in text and "500" not in text, text
    assert "TimeoutError" in text, f"the failure class must still be logged: {text}"


def t_zip_one_terminal_signal_per_archive():
    """N abandoned archives, N cancel signals — never N+1 and never zero."""
    metrics.reset()

    def body(url, **k):
        return b"%PDF-1.4 " + b"q" * 4096

    for _ in range(3):
        job = S.ZipJob()
        with mock.patch.object(S.http, "fetch", body):
            it = S.zip_iter([(f"f{i}.pdf", f"http://x/{i}.pdf")
                             for i in range(40)], job)
            assert next(it)[:2] == b"PK"
            it.close()                          # repeated early disconnect
            assert job.done.wait(5), "pump did not exit after an early disconnect"
        assert job.outcome() == "cancelled", job.outcome()
        job.finish()                            # a late second call must not count
    assert zip_counts() == {("cancelled", "all", "fresh"): 3}, zip_counts()


def t_prewarm_uses_group_semester():
    """A code-less subject is warmed under the same key the detail page uses."""
    def run():
        rows = [{"code": "", "name": "No Code Subject"}]
        with mock.patch.object(S, "group_id", lambda key: 7), \
             mock.patch.object(S, "group_subjects", lambda gid: rows), \
             mock.patch.object(S, "_group_semester", lambda gid: 3), \
             mock.patch.object(S.dspace, "lookup", ok_adapter("dspace")), \
             mock.patch.object(S.thehelpers, "lookup", ok_adapter("thehelpers")):
            S.kick("netid", "grp")
            for fn in THREADS:
                fn()
        key = S._key("dspace", {"code": "", "name": "No Code Subject", "semester": 3})
        assert key in STORE, sorted(STORE)
    patched(run)


def test_helper_suite():
    """pytest shim: the module-level checks above are the real runner."""
    assert not FAILS, FAILS


for name, fn in [
    ("no catalog -> None / pending / empty search", t_catalog_missing),
    ("fresh catalog -> served and not pending", t_catalog_fresh),
    ("stale catalog -> still served, pending true", t_catalog_stale),
    ("find_subject: exact code, normalised name, semester tie", t_find_subject),
    ("search() ranks the cached catalog", t_search_ranks_catalog),
    ("missing subject payloads -> two pending dicts", t_missing_payloads_pending),
    ("fresh subject payloads -> stored statuses, stale false", t_fresh_payloads),
    ("stale subject payloads -> stale true + one refresh each", t_stale_payloads_refresh),
    ("pending fetches are deduped by the per-key lock", t_pending_dedupes),
    ("source_status ready only when both sources are cached", t_source_status),
    ("kick builds catalog and prewarms this group", t_kick_builds_catalog_and_prewarms),
    ("prewarm caps at 10 subjects", t_prewarm_caps_at_ten),
    ("prewarm skips subjects whose two sources are already cached", t_prewarm_skips_cached),
    ("kick skips a fresh catalog, still prewarms", t_kick_skips_fresh_catalog),
    ("status() reports catalog and subject cache state", t_status),
    ("error payloads go stale after ERROR_TTL, not SUBJECT_TTL", t_error_ttl_short),
    ("a failed refresh keeps the previous good payload", t_failed_refresh_keeps_previous),
    ("a partial catalog retries after an hour", t_partial_catalog_retries_soon),
    ("an adapter-returned error keeps the last good payload", t_normal_error_keeps_previous),
    ("the poll path never refreshes stale data", t_poll_never_refreshes_stale),
    ("source_status requires fresh payloads", t_source_status_requires_fresh),
    ("idle per-key locks are dropped", t_locks_are_dropped),
    ("prewarm keys code-less subjects by group semester", t_prewarm_uses_group_semester),
    ("a pre-v2 payload is ignored, never served", t_legacy_payload_is_ignored),
    ("bundle() resolves links and de-dupes names", t_bundle_resolves_and_dedupes),
    ("zip_iter() streams a valid archive", t_zip_iter_streams_a_valid_archive),
    ("zip outcome: full / partial / failed / empty, one signal each",
     t_zip_classifies_full_partial_failed_empty),
    ("zip cancel before the first byte stops the archive", t_zip_cancel_before_first_byte),
    ("zip cancel mid-stream leaves a prefix, not a buffer", t_zip_cancel_mid_stream),
    ("zip cancel releases a producer wedged on a full queue",
     t_zip_cancel_with_full_queue),
    ("zip member timeout/error is counted, never named in the log",
     t_zip_member_errors_are_counted_not_named),
    ("repeated early disconnect -> one terminal signal per archive",
     t_zip_one_terminal_signal_per_archive),
    ]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  helper service suite")
