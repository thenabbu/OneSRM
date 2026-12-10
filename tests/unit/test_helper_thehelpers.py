#!/usr/bin/env python3
"""Helper adapter suite: THE HELPER parsers against captured live HTML.

Offline: app.helper.http.fetch is monkeypatched in every network test.
Runner: standalone (CI/gates run `DATA_DIR=$(mktemp -d) PYTHONPATH=. python
tests/unit/test_helper_thehelpers.py`), exit non-zero on failure.
"""
import atexit
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
TMP = tempfile.mkdtemp(prefix="osrm-helper-th-")
os.environ["DATA_DIR"] = TMP
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

from unittest import mock  # noqa: E402

from app.helper import http as H  # noqa: E402
from app.helper import thehelpers as T  # noqa: E402

FIX = os.path.join(REPO, "tests", "fixtures", "helper")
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


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8", errors="replace") as fh:
        return fh.read()


DSA = {"code": "21CSC201J", "name": "Data Structures And Algorithm",
       "semester": 3, "href": "/semesters/3/subjects/Data%20Structures%20And%20Algorithm"}


def t_parse_listing():
    rows = T.parse_listing(fixture("thehelpers_sem3.html"), 3)
    assert len(rows) == 69, f"expected 69 subject rows, got {len(rows)}"
    hit = next(r for r in rows if r["code"] == "21CSC201J")
    assert hit["name"] == "Data Structures And Algorithm", hit
    assert hit["href"] == DSA["href"], hit
    assert hit["semester"] == 3, hit


def t_parse_electives_row_without_code():
    page = ('<a class="subject-row" href="/semesters/5/subjects/2D%20Materials">'
            '<span class="subject-row-copy"><b>2D Materials and Applications</b>'
            '<small>Offered in Semester V</small></span></a>')
    rows = T.parse_listing(page, "electives")
    assert len(rows) == 1, rows
    assert rows[0]["code"] == "" and rows[0]["semester"] == "electives", rows
    assert rows[0]["name"] == "2D Materials and Applications", rows


def t_build_catalog_partial():
    semesters = fixture("thehelpers_semesters.html")
    sem3 = fixture("thehelpers_sem3.html")
    electives = ('<a class="subject-row" href="/semesters/5/subjects/Elective%20One">'
                 '<b>Elective One</b><span class="subject-code">21CSE999T</span></a>')

    def fake(url, **kw):
        if url.endswith("/semesters"):
            return semesters
        if "/semesters/8?" in url:
            raise H.HelperError("semester 8 is down")
        if "/semesters/3?" in url:
            return sem3
        if "/semesters/" in url:
            n = url.rsplit("/semesters/", 1)[-1].split("?", 1)[0]
            return (f'<a class="subject-row" href="/semesters/{n}/subjects/Filler%20{n}">'
                    f'<b>Filler {n}</b><span class="subject-code">21XXX00{n}T</span></a>')
        if url.endswith("/electives"):
            return electives
        return None

    with mock.patch.object(H, "fetch", fake):
        cat = T.build_catalog()
    assert cat["fetched_at"] > 0, cat
    hrefs = [s["href"] for s in cat["subjects"]]
    assert len(hrefs) > 50, len(hrefs)        # one dead semester stays partial
    assert len(hrefs) == len(set(hrefs)), "repeated elective rows survive dedupe"
    assert any(s["code"] == "21CSC201J" and s["semester"] == 3 for s in cat["subjects"])
    assert any(s["name"] == "Elective One" and s["semester"] == "electives"
               for s in cat["subjects"])


def t_lookup_groups_and_folder_expansion():
    subject_html = fixture("thehelpers_subject_dsa.html")
    folder_html = fixture("thehelpers_folder_pyqs.html")

    def fake(url, **kw):
        return folder_html if "folder-viewer" in url else subject_html

    with mock.patch.object(H, "fetch", fake):
        r = T.lookup(dict(DSA))
    assert r["status"] == "ok", r
    labels = [g["label"] for g in r["groups"]]
    assert labels == ["PYQs", "Notes", "Syllabus"], labels
    pyqs = next(g for g in r["groups"] if g["key"] == "pyqs")
    assert len(pyqs["items"]) >= 15, len(pyqs["items"])       # 13 direct + folder children
    file_item = next(i for i in pyqs["items"] if i["title"] == "DSA CT 1 - Ans Key.docx")
    assert file_item["kind"] == "docx", file_item
    assert file_item["meta"] == "PYQ CT 2024 & 2025", file_item
    assert file_item["url"].startswith(T.BASE + "/file-viewer?document=v1."), file_item
    assert all(not i["title"].startswith("v1.") for g in r["groups"] for i in g["items"])
    syl = next(g for g in r["groups"] if g["key"] == "syllabus")
    assert len(syl["items"]) == 1 and syl["items"][0]["url"].startswith(T.BASE + "/file-viewer?")


def t_raw_token_title_defence():
    assert T._title("v1.ABC.def") == "Untitled", T._title("v1.ABC.def")
    assert T._title("") == "Untitled"
    assert T._title("x" * 120) == "Untitled"
    assert T._title("DSA CT 1 - Ans Key.docx") == "DSA CT 1 - Ans Key.docx"


def t_missing_resource_is_empty():
    page = '<html><script>self.__next_f.push([1,"{\\"x\\":1}"])</script></html>'
    with mock.patch.object(H, "fetch", lambda *a, **k: page):
        r = T.lookup({"href": "/semesters/3/subjects/Nope"})
    assert r["status"] == "empty" and r["groups"] == [], r


def t_network_failure_is_error():
    def boom(*a, **k):
        raise H.HelperError("down")

    with mock.patch.object(H, "fetch", boom):
        r = T.lookup(dict(DSA))
    assert r["status"] == "error", r
    assert r["error"] == "THE HELPER is not responding", r
    assert r["groups"] == [] and r["fetched_at"] == 0, r


def t_no_href_is_empty_without_fetch():
    def boom(*a, **k):
        raise AssertionError("lookup must not fetch without an href or int semester")

    with mock.patch.object(H, "fetch", boom):
        r = T.lookup({"code": "21CSC201J", "name": "Data Structures", "semester": None})
    assert r["status"] == "empty", r


def t_abs_rejects_foreign_hosts():
    """A poisoned catalog href must not become a server-side fetch."""
    assert T._abs("http://169.254.169.254/latest") == ""
    assert T._abs("https://evil.example/x") == ""
    assert T._abs("/file-viewer?document=v1.x") == T.BASE + "/file-viewer?document=v1.x"
    assert T._abs("https://files.thehelpers.tech/a.pdf") == "https://files.thehelpers.tech/a.pdf"


def t_direct_unwraps_a_viewer_page():
    """A zip needs the file, not the viewer: the page holds the real URL."""
    page = ('<html><script>{"x":"https://files.thehelpers.tech/Sem%201/Chem/'
            'PYQ%20Nov%202024.pdf"}</script></html>')
    with mock.patch.object(H, "fetch", lambda *a, **k: page):
        assert T.direct("https://thehelpers.tech/file-viewer?document=v1.x") == \
            "https://files.thehelpers.tech/Sem%201/Chem/PYQ%20Nov%202024.pdf"
    with mock.patch.object(H, "fetch", lambda *a, **k: "<html>no file here</html>"):
        assert T.direct("https://thehelpers.tech/file-viewer?document=v1.y") is None


def t_js_unescape_keeps_utf8():
    """unicode_escape used to turn Café into CafÃ©."""
    assert T._js_unescape("Café") == "Café"
    assert T._js_unescape("Caf\\u00e9") == "Café"
    assert T._js_unescape("a\\/b") == "a/b"


def t_partial_flag_on_dead_listing():
    semesters = fixture("thehelpers_semesters.html")
    sem3 = fixture("thehelpers_sem3.html")

    def fake(url, **kw):
        if url.endswith("/semesters"):
            return semesters
        if "/semesters/8?" in url:
            raise H.HelperError("dead")
        return sem3

    with mock.patch.object(H, "fetch", fake):
        cat = T.build_catalog()
    assert cat["partial"] is True, cat.get("partial")


def t_folder_outage_is_error_not_empty():
    """A folder fetch outage must not cache the subject as 'nothing here'."""
    subject_html = fixture("thehelpers_subject_dsa.html")

    def fake(url, **kw):
        if "folder-viewer" in url:
            raise H.HelperError("folder down")
        return subject_html

    with mock.patch.object(H, "fetch", fake):
        r = T.lookup(dict(DSA))
    assert r["status"] in ("error", "ok"), r       # ok only if a file was inline
    if r["status"] == "error":
        assert r["error"], r


def t_malformed_category_never_raises():
    html = ('<script>self.__next_f.push([1,"{\\"resource\\":{\\"pyqs\\":123,\\"notes\\":[]}}"])</script>')
    with mock.patch.object(H, "fetch", lambda *a, **k: html):
        r = T.lookup(dict(DSA))
    assert r["status"] in ("empty", "error"), r


def t_folder_depth_terminates():
    folder_page = ('<html><script>self.__next_f.push([1,"{\\"href\\":'
                   '\\"/folder-viewer?document=v1.AAA\\",\\"children\\":[\\"L1\\"]}"])'
                   '</script></html>')
    subject_page = ('<html><script>self.__next_f.push([1,"{\\"resource\\":'
                    '{\\"notes\\":[{\\"name\\":\\"Unit 1\\",'
                    '\\"url\\":\\"/folder-viewer?document=v1.TOP\\"}]}}"])</script></html>')
    calls = []

    def fake(url, **kw):
        if "folder-viewer" in url:
            calls.append(url)
            return folder_page
        return subject_page

    with mock.patch.object(H, "fetch", fake):
        r = T.lookup({"href": "/semesters/3/subjects/Nested"})
    assert r["status"] == "empty", r           # no files, only folders
    assert len(calls) == T.MAX_DEPTH, f"depth cap should stop after {T.MAX_DEPTH} folder pages: {calls}"


def test_helper_suite():
    """pytest shim: the module-level checks above are the real runner."""
    assert not FAILS, FAILS


for name, fn in [
    ("semester listing parses every subject row (name+code+href)", t_parse_listing),
    ("electives rows may omit the subject-code span", t_parse_electives_row_without_code),
    ("build_catalog stays partial when one semester dies", t_build_catalog_partial),
    ("subject payload: groups in order, folder expanded, syllabus", t_lookup_groups_and_folder_expansion),
    ("raw v1. document tokens never become titles", t_raw_token_title_defence),
    ("missing resource payload -> empty", t_missing_resource_is_empty),
    ("network failure -> error dict", t_network_failure_is_error),
    ("no href and no int semester -> empty, no fetch", t_no_href_is_empty_without_fetch),
    ("folder expansion respects the depth cap and terminates", t_folder_depth_terminates),
    ("_abs refuses foreign hosts", t_abs_rejects_foreign_hosts),
    ("direct() unwraps a viewer page to the file URL", t_direct_unwraps_a_viewer_page),
    ("_js_unescape preserves literal UTF-8", t_js_unescape_keeps_utf8),
    ("a dead listing marks the catalog partial", t_partial_flag_on_dead_listing),
    ("a folder outage is an error, not an empty", t_folder_outage_is_error_not_empty),
    ("a malformed category never raises", t_malformed_category_never_raises),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  helper thehelpers suite")
