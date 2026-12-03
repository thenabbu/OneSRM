"""Login Flow UX Guide — source-level checks (no server, no portal traffic).
Complements test_login_guide_check (DOM) and test_login_guide_server (live HTTP).

One pytest case per §-item; the old `ck(item, cond, ev)` rows are the CHECKS
registry, evaluated inside the test so a missing file is a failed case rather
than a collection error.
"""
import os
import re

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# The login flow is spread over several modules now: the facade, the scraper's
# captcha loop, and the sync routes where api_login/api_login_preflight live.
# Read the modules that can emit USER-FACING text. Deliberately NOT a blanket
# glob of app/**: migrations.py and db.py are full of SQL DDL ("CREATE TABLE IF
# NOT EXISTS"), which the §5 enumeration check would read as account-existence
# wording -- a false positive, not a leak.
_LOGIN_MODULES = ("app/app.py", "app/scraper.py", "app/routes_sync.py")


def _read(path):
    with open(os.path.join(REPO, path), encoding="utf-8") as fh:
        return fh.read()


def _login_api_body(app):
    """The api_login body: from its def to the next route."""
    body = app[app.find("def api_login("):]
    return body[:body.find("\ndef api_refresh", 10)]


CHECKS = []


def ck(item, fn, ev=""):
    CHECKS.append((item, fn, ev))


@pytest.fixture(scope="module")
def app_source():
    return "".join(_read(f) for f in _LOGIN_MODULES)


@pytest.fixture(scope="module")
def login_js():
    return _read("app/static/login.js")


# §1 normalization lives server-side on EVERY credential route, not just /api/login
@pytest.mark.parametrize("route", ["def api_login(", "def api_login_preflight("])
def test_normalization_in_credential_route(app_source, route):
    i = app_source.find(route)
    seg = app_source[i:i + 1200]  # api_login validates JSON for ~15 lines before netid
    ev = (seg.split("\n")[15:17]
          and re.search(r'netid = .*', seg).group(0)[:100])
    assert re.search(r'\.strip\(\)\.lower\(\)\.split\("@"\)\[0\]', seg), (
        f"§1 normalization (strip+lower+strip-domain) in {route[:-1]} — {ev}")


# §2 paste: no handler, no preventDefault, no readonly games in login.js
ck("§2 no paste handler anywhere in login.js",
   lambda login_js: "paste" not in login_js, "grep 'paste' -> 0")
ck("§2 no readonly toggling on the password field",
   lambda login_js: "readOnly" not in login_js and "readonly" not in login_js)


# §5 enumeration: no account-existence wording in the whole app, ever
def _no_account_existence_wording(app_source):
    exist = re.findall(
        r"(?i)no such|not exist|does not exist|no account|unknown user|user not found",
        app_source)
    return not exist, f"matches={exist}"


# §5 the credential rejection is ONE fixed generic string (portal text is never relayed)
ck("§5 credential failure is a single fixed generic message",
   lambda app_source: 'sync_error("bad_credentials", '
                      '"invalid credentials — check your NetID/password")' in app_source)
ck("§5 /api/login passes the mapped error through with no per-netid branch",
   lambda app_source: "res[\"error\"]" in _login_api_body(app_source)
   and not re.search(r"if .*(exists|found|known)", _login_api_body(app_source)),
   "no existence branch between fetch_attendance and the response")

# §4 documents the deliberate skip: no conditional-UI call in source
ck("§4 no conditional-UI passkey call in login.js (deliberate skip, see PR)",
   lambda login_js: "mediation" not in login_js and "credentials.get" not in login_js)

# §5 no vague lockout wording survives
ck("§5 no 'Try again later' anywhere in the API",
   lambda app_source: "Try again later." not in app_source)


def test_no_account_existence_wording_anywhere(app_source):
    ok, ev = _no_account_existence_wording(app_source)
    assert ok, f"§5 zero account-existence wording anywhere in app.py — {ev}"


@pytest.mark.parametrize("item,fn,ev", CHECKS, ids=[c[0] for c in CHECKS])
def test_login_guide_static(item, fn, ev, app_source, login_js):
    ok = fn(login_js) if "login.js" in item else fn(app_source)
    assert ok, item + (f"  — {ev}" if ev else "")