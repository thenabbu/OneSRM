#!/usr/bin/env python3
"""Helper adapter suite: SRM DSpace search-page parsing (captured live HTML).

Offline: app.helper.http.fetch is monkeypatched in every test.
Runner: standalone, exit non-zero on failure.
"""
import atexit
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
TMP = tempfile.mkdtemp(prefix="osrm-helper-ds-")
os.environ["DATA_DIR"] = TMP
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

from unittest import mock  # noqa: E402

from app.helper import dspace as D  # noqa: E402
from app.helper import http as H  # noqa: E402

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


def _patched(page, calls=None):
    def fake(url, **kw):
        if calls is not None:
            calls.append(url)
        return page
    return fake


def t_code_search_parse():
    with mock.patch.object(H, "fetch", _patched(fixture("dspace_search_code.html"))):
        r = D.lookup({"code": "21CSC201J", "name": "Data Structures And Algorithm", "semester": 3})
    assert r["status"] == "ok", r
    assert len(r["groups"]) == 1, r["groups"]
    g = r["groups"][0]
    assert (g["key"], g["label"]) == ("papers", "Question papers"), g
    assert len(g["items"]) == 10, len(g["items"])
    # order is covered by t_papers_sort_newest_first; this one proves the row shape
    row = next(i for i in g["items"] if i["url"].endswith("/9706"))
    assert row["title"] == "Data Structures And Algorithms", row
    assert row["meta"] == "Jun-2025", row
    assert row["kind"] == "", row


def t_code_filter_drops_other_codes():
    with mock.patch.object(H, "fetch", _patched(fixture("dspace_search_code.html"))):
        r = D.lookup({"code": "21CSC999J", "name": ""})
    assert r["status"] == "empty" and r["groups"] == [], r


def t_name_filter():
    with mock.patch.object(H, "fetch", _patched(fixture("dspace_search_name.html"))):
        r = D.lookup({"code": "", "name": "Data Structures"})
    assert r["status"] == "ok", r
    items = r["groups"][0]["items"]
    assert items, r
    for it in items:
        low = it["title"].lower()
        assert "data" in low and "structures" in low, it


def t_name_filter_drops_non_matches():
    with mock.patch.object(H, "fetch", _patched(fixture("dspace_search_name.html"))):
        r = D.lookup({"code": "", "name": "Quantum Mechanics"})
    assert r["status"] == "empty", r


def t_empty_page():
    with mock.patch.object(H, "fetch", _patched(fixture("dspace_search_empty.html"))):
        r = D.lookup({"code": "21CSC201J", "name": ""})
    assert r["status"] == "empty", r
    assert r["error"] == "" and r["groups"] == [], r


def t_papers_sort_newest_first():
    """DSpace returns relevance order; the chip grid reads best newest-first."""
    page = open(os.path.join(FIX, "dspace_search_code.html"), encoding="utf-8",
                errors="replace").read()
    with mock.patch.object(H, "fetch", lambda *a, **k: page):
        r = D.lookup({"code": "21CSC201J", "name": ""})
    metas = [i["meta"] for i in r["groups"][0]["items"]]
    keys = [D._session_key({"meta": m}) for m in metas]
    assert keys == sorted(keys, reverse=True), metas


def t_direct_reads_the_bitstream():
    """A handle page links the PDF one level down; the zip needs that link."""
    page = '<html><a href="/bitstream/123456789/9915/1/21MAB101T%2030.05.2025%20AN.pdf">PDF</a></html>'
    with mock.patch.object(H, "fetch", lambda *a, **k: page):
        assert D.direct("http://dspace.srmist.edu.in/handle/123456789/9915") == \
            "http://dspace.srmist.edu.in/bitstream/123456789/9915/1/21MAB101T%2030.05.2025%20AN.pdf"
    with mock.patch.object(H, "fetch", lambda *a, **k: "<html>no files</html>"):
        assert D.direct("http://dspace.srmist.edu.in/handle/1") is None


def t_network_error():
    def boom(*a, **k):
        raise H.HelperError("down")

    with mock.patch.object(H, "fetch", boom):
        r = D.lookup({"code": "21CSC201J", "name": ""})
    assert r["status"] == "error", r
    assert r["error"] == "DSpace did not answer", r
    assert r["groups"] == [], r


def t_malformed_page_is_error():
    with mock.patch.object(H, "fetch", _patched("<html><body>maintenance</body></html>")):
        r = D.lookup({"code": "21CSC201J", "name": ""})
    assert r["status"] == "error", r


def t_query_is_urlencoded():
    calls = []
    with mock.patch.object(H, "fetch", _patched(fixture("dspace_search_name.html"), calls)):
        D.lookup({"code": "", "name": "Data Structures"})
    assert len(calls) == 1, calls
    assert "/simple-search?" in calls[0] and "query=Data+Structures" in calls[0], calls[0]


def t_no_term_is_empty():
    def boom(*a, **k):
        raise AssertionError("must not fetch without a code or name")

    with mock.patch.object(H, "fetch", boom):
        r = D.lookup({"code": "-", "name": ""})
    assert r["status"] == "empty", r


def t_unicode_name_filter():
    """A non-ASCII name must still filter, not admit every row."""
    page = ('<tr><td headers="t1">Jun-2025</td>'
            '<td headers="t2"><a href="/handle/123456789/1">Unrelated Paper</a></td>'
            '<td headers="t3">21XXX001T</td></tr>')
    with mock.patch.object(H, "fetch", lambda *a, **k: page):
        r = D.lookup({"code": "-", "name": "naïve methods"})
    assert r["status"] == "empty", r
    assert D._words("naïve") == ["naïve"], D._words("naïve")


def t_nbsp_no_results_is_empty():
    """DSpace writes the no-results sentence with &nbsp;."""
    page = "<html><body><p>Search produced no&nbsp;results.</p></body></html>"
    with mock.patch.object(H, "fetch", lambda *a, **k: page):
        r = D.lookup({"code": "21CSC201J", "name": ""})
    assert r["status"] == "empty", r


def t_malformed_row_is_error():
    """A matched row without a handle link is a parse failure, not 'no results'."""
    page = ('<tr><td headers="t1">Jun-2025</td>'
            '<td headers="t2">21CSC201J broken row</td>'
            '<td headers="t3">21CSC201J</td></tr>')
    with mock.patch.object(H, "fetch", lambda *a, **k: page):
        r = D.lookup({"code": "21CSC201J", "name": ""})
    assert r["status"] == "error", r


def test_helper_suite():
    """pytest shim: the module-level checks above are the real runner."""
    assert not FAILS, FAILS


for name, fn in [
    ("code search parses dates, titles, handles (cap 12)", t_code_search_parse),
    ("code filter drops papers for another course", t_code_filter_drops_other_codes),
    ("free-text filter keeps every-word title matches", t_name_filter),
    ("free-text filter drops non-matching rows", t_name_filter_drops_non_matches),
    ("no hits -> empty", t_empty_page),
    ("network failure -> error dict", t_network_error),
    ("unparseable page -> error dict", t_malformed_page_is_error),
    ("search term is urlencoded", t_query_is_urlencoded),
    ("no code and no name -> empty, no fetch", t_no_term_is_empty),
    ("non-ASCII name still filters rows", t_unicode_name_filter),
    ("&nbsp; in the no-results marker -> empty", t_nbsp_no_results_is_empty),
    ("a matched row without a link -> error", t_malformed_row_is_error),
    ("direct() reads the bitstream behind a handle", t_direct_reads_the_bitstream),
    ("papers are ordered newest session first", t_papers_sort_newest_first),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  helper dspace suite")
