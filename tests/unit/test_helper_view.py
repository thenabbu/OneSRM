"""Helper view-model suite — the page logic that sits between cache and template.

Offline: service calls, the timetable (group_id/group_subjects) and the DB are
stubbed; no Flask request, no network, no cache table.

Contract:
  * _resolve never raises on hostile input (a 5,000-digit `sem` was a 500)
  * the detail poll URL is present whenever a source is pending OR stale
  * the catalogue poll URL is present whenever the catalogue is stale/missing
  * every source renders through the same label/status/groups shape
  * the offline shell must blank the model (`helper` in _PII_KEYS)
"""
import io
import os
import sys
import tempfile
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="osrm-helper-view-"))
sys.path.insert(0, REPO)

from unittest import mock  # noqa: E402

import app.views.helper as V  # noqa: E402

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


ENTRY = {"code": "21CSC201J", "name": "Data Structures And Algorithm",
         "semester": 3, "href": "/semesters/3/subjects/Data%20Structures"}


def t_resolve_code():
    with mock.patch.object(V.service, "find_subject", lambda **k: dict(ENTRY)):
        got = V._resolve({"subject": "21csc201j", "sem": "3"})
    assert got["code"] == "21CSC201J" and got["name"] == "Data Structures And Algorithm", got
    assert got["href"].endswith("Data%20Structures"), got


def t_resolve_name():
    with mock.patch.object(V.service, "find_subject", lambda **k: dict(ENTRY)):
        got = V._resolve({"subject": "Data Structures And Algorithm", "sem": "3"})
    assert got["code"] == "21CSC201J", got


def t_resolve_hostile_semester():
    """A 5,000-digit sem used to raise int() -> 500."""
    huge = "9" * 5000
    with mock.patch.object(V.service, "find_subject", lambda **k: None):
        got = V._resolve({"subject": "Some Subject", "sem": huge})
    assert got is not None and got["semester"] is None, got


def t_resolve_empty():
    assert V._resolve({}) is None
    assert V._resolve({"subject": "   "}) is None


def t_href_encodes():
    href = V._href({"code": "", "name": "Data Structures & Algorithms", "semester": 3})
    assert href.startswith("/helper?subject="), href
    assert "%26" in href or "Data+Structures" in href, href


def _payload(source, status="ok", stale=False, fetched=0, groups=None):
    if groups is None:
        groups = [{"key": "a", "label": "A",
                   "items": [{"title": "x", "url": "u", "meta": "", "direct": ""}]}]
    return {"source": source, "status": status, "error": "", "fetched_at": fetched,
            "stale": stale, "groups": groups}


def _groups_for(source):
    """The cards each source really returns: dspace papers, thehelpers three."""
    if source == "dspace":
        keys = [("papers", "Question papers")]
    else:
        keys = [("pyqs", "PYQs"), ("notes", "Notes"), ("examStrategies", "Exam strategies")]
    return [{"key": k, "label": lab,
             "items": [{"title": "unit 1", "url": "u", "meta": "", "kind": "pdf",
                        "direct": "https://files.example/a.pdf"}]}
            for k, lab in keys]


def t_selected_pending_polls():
    payloads = [_payload("dspace", "pending"), _payload("thehelpers")]
    with mock.patch.object(V.service, "subject_payloads", lambda s, kick=False: payloads):
        got = V._selected(dict(ENTRY))
    assert got["poll_url"].startswith("/api/helper/subject?"), got


def t_selected_stale_polls():
    payloads = [_payload("dspace", "ok", stale=True, fetched=1),
                _payload("thehelpers", "ok", stale=True, fetched=1)]
    with mock.patch.object(V.service, "subject_payloads", lambda s, kick=False: payloads):
        got = V._selected(dict(ENTRY))
    assert got["poll_url"], got
    assert got["cards"], got
    assert all(c["note"].endswith("refreshing") for c in got["cards"]), got["cards"]


def t_selected_fresh_no_poll():
    payloads = [_payload("dspace", groups=_groups_for("dspace")),
                _payload("thehelpers", groups=_groups_for("thehelpers"))]
    with mock.patch.object(V.service, "subject_payloads", lambda s, kick=False: payloads):
        got = V._selected(dict(ENTRY))
    assert got["poll_url"] == "", got
    # one card per content type, sources merged, empties dropped
    assert [c["label"] for c in got["cards"]] == [
        "Question papers", "Previous year papers", "Notes", "Exam strategies"], got["cards"]
    assert got["cols"] == 4, got["cols"]


def t_title_case_only_touches_upper_names():
    assert V._title("DATA STRUCTURES AND ALGORITHMS") == "Data Structures and Algorithms"
    assert V._title("OPERATING SYSTEMS") == "Operating Systems"
    assert V._title("AI AND ML") == "AI and ML"
    assert V._title("Data Structures") == "Data Structures"      # already cased
    assert V._title("21CSC201J") == "21CSC201J"                 # a code is left alone


def t_view_shape_and_polls():
    # column 3 of the portal's course table is the SEMESTER (verified against a
    # live account: sem-1 courses carry 1, sem-2 carry 2). A previous-semester
    # row must not reach the list.
    rows = [("21CSC201J", "Data Structures And Algorithm", 3, 0),
            ("21CSS101J", "Programming for Problem Solving", 1, 0)]
    with mock.patch.object(V.service, "kick", lambda *a: None), \
         mock.patch.object(V.service, "catalog_pending", lambda: True), \
         mock.patch.object(V.service, "catalog", lambda: None), \
         mock.patch.object(V.service, "search", lambda q, limit=20: []), \
         mock.patch.object(V.service, "find_subject", lambda **k: None), \
         mock.patch.object(V.service, "subject_payloads",
                           lambda s, kick=False: [_payload("dspace", "pending"),
                                                  _payload("thehelpers", "pending")]), \
         mock.patch.object(V, "group_id", lambda key: 1), \
         mock.patch.object(V, "group_subjects", lambda gid: rows), \
         mock.patch.object(V, "_semester_int", lambda s: 3):
        got = V.helper_view("zz9999", "grp", {"Semester": "III SEMESTER"}, {})
    assert got["catalog_pending"] is True, got
    assert got["poll_url"] == "/api/helper/status", got
    assert len(got["subjects"]) == 1 and got["subjects"][0]["code"] == "21CSC201J", got


def t_shell_blanks_helper():
    # Importing dashboard standalone re-enters the view cycle; read the pin.
    src = open(os.path.join(REPO, "app", "views", "dashboard.py")).read()
    block = src.split("_PII_KEYS = (", 1)[1].split(")", 1)[0]
    assert '"helper"' in block, block


def t_zip_route_headers_and_disconnect():
    """The zip route keeps its headers; a client that leaves cancels the archive
    through the response close, and one that reads it all keeps 'full'.

    This is the only place the disconnect is proved against the REAL Flask
    response: `call_on_close` is what fires when the WSGI server drops a stream
    the browser abandoned, and it is the only cancel signal for a generator that
    never started.
    """
    import app.app as A  # boots the factory; DATA_DIR is the temp dir above
    from app.blueprints import helper as H
    from app.helper import service as S

    made = []

    class RecordingJob(S.ZipJob):
        def __init__(self, source=None, stale=False):
            super().__init__(source, stale=stale)
            made.append(self)

    entries = [("a.pdf", "http://x/a.pdf")]
    subject = {"code": "21CSC201J", "name": "", "semester": 3}

    def fake_bundle(subject=None, source=None, group_key=None, stale=None):
        if stale is not None:
            stale.append("dspace")      # prove the view forwards this to ZipJob
        return list(entries)
    with A.app.test_request_context("/helper/zip?subject=21CSC201J&src=dspace"):
        with mock.patch.object(H, "get_current_user", lambda: {"netid": "zz9999"}), \
             mock.patch.object(H, "_resolve", lambda args: dict(subject)), \
             mock.patch.object(S, "bundle", fake_bundle), \
             mock.patch.object(S, "ZipJob", RecordingJob), \
             mock.patch.object(S.http, "fetch", lambda url, **k: b"%PDF-1.4 A"):
            # 1. the client disconnects before the first byte
            resp = H.download_helper_zip()
            assert resp.mimetype == "application/zip", resp.mimetype
            assert resp.headers["Content-Disposition"] == \
                'attachment; filename="21CSC201J.zip"', resp.headers["Content-Disposition"]
            assert resp.headers["Cache-Control"] == "no-store", dict(resp.headers)
            resp.close()
            job = made[0]
            assert job.cancelled.is_set(), "closing the response must cancel the archive"
            assert job.done.wait(5), "the producer did not exit after the client left"
            assert job.outcome() == "cancelled", job.outcome()

            # 2. a response that IS read still streams a valid archive, and its
            #    own teardown must not relabel a delivered archive as cancelled
            made.clear()
            resp = H.download_helper_zip()
            body = b"".join(resp.response)
            resp.close()
            job = made[-1]
            assert job.done.wait(5), "the producer did not exit after a full read"
            assert job.outcome() == "full", job.outcome()
            assert job.stale is True, "a stale payload must reach the job"
    zf = zipfile.ZipFile(io.BytesIO(body))
    assert zf.namelist() == ["a.pdf"], zf.namelist()
    assert zf.read("a.pdf") == b"%PDF-1.4 A" and zf.testzip() is None

    # 3. a HEAD has no body, and must not start a single download for one
    calls = []
    with A.app.test_request_context("/helper/zip?subject=21CSC201J&src=dspace",
                                    method="HEAD"):
        with mock.patch.object(H, "get_current_user", lambda: {"netid": "zz9999"}), \
             mock.patch.object(H, "_resolve", lambda args: dict(subject)), \
             mock.patch.object(S, "bundle", fake_bundle), \
             mock.patch.object(S.http, "fetch", lambda url, **k: calls.append(url)):
            head = H.download_helper_zip()
            assert head.headers["Content-Disposition"] == \
                'attachment; filename="21CSC201J.zip"', head.headers
            assert head.get_data() == b"", head.get_data()
    assert calls == [], f"a HEAD started {len(calls)} download(s)"


def test_helper_view_suite():
    assert not FAILS, FAILS


for name, fn in [
    ("_resolve: course code", t_resolve_code),
    ("_resolve: name only", t_resolve_name),
    ("_resolve: hostile semester is ignored, not a 500", t_resolve_hostile_semester),
    ("_resolve: empty input", t_resolve_empty),
    ("_href URL-encodes the subject", t_href_encodes),
    ("_selected: a pending source sets the poll URL", t_selected_pending_polls),
    ("_selected: stale sources poll and say refreshing", t_selected_stale_polls),
    ("_selected: fresh sources do not poll", t_selected_fresh_no_poll),
    ("_title: title-cases ALL-CAPS names only", t_title_case_only_touches_upper_names),
    ("helper_view: catalogue pending + subject rows", t_view_shape_and_polls),
    ("helper_view: the offline shell blanks the model", t_shell_blanks_helper),
    ("/helper/zip keeps its headers, and a disconnect cancels the archive",
     t_zip_route_headers_and_disconnect),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  helper view suite")
