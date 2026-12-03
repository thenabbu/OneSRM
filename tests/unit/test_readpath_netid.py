"""P7.1 read path, server side: `<body data-netid>` is the cache key.

Checks:
  - layout.session_netid() passes a valid netid through and BLANKS anything
    that is not the netid grammar (that value keys a student's IndexedDB rows,
    so a junk value must never reach the page).
  - every page template that renders a <body> consumes it — login.html must not.
  - presentation() actually passes it (source check — the render needs a DB).

Self-contained: no server, no DB, no DATA_DIR.
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
TEMPLATES = REPO / "app" / "templates"


@pytest.fixture
def session_netid():
    from app.views.layout import session_netid

    return session_netid


def test_valid_netid_passes_through(session_netid):
    assert session_netid("ng2776") == "ng2776"
    assert session_netid("ab") == "ab"          # shortest legal
    assert session_netid("a" * 20) == "a" * 20  # longest legal


def test_anything_off_grammar_is_blanked(session_netid):
    # Each of these would become a cache key if it reached the page.
    for junk in (None, "", "   ", "NG2776", "ng 2776", 'ng"2776', "ng<2776",
                 "ng2776<script>", "a", "a" * 21, "ng-2776", "ng2776\n"):
        assert session_netid(junk) == "", f"{junk!r} must not survive as a cache key"


def _inherits_base(p):
    return 'extends "base.html"' in p.read_text()


def test_every_account_template_emits_data_netid():
    """Every page either carries `<body data-netid>` itself or inherits it from
    base.html — and login.html does neither, because it is pre-auth."""
    carriers, inherited, neither = [], [], []
    for f in sorted(TEMPLATES.glob("*.html")):
        body = re.search(r"<body[^>]*>", f.read_text())
        if body:
            (carriers if "data-netid" in body.group(0) else neither).append(f.name)
        elif _inherits_base(f):
            inherited.append(f.name)
        else:
            neither.append(f.name)

    # Positive control: something must actually carry it, or the assertion
    # below proves nothing.
    assert carriers == ["base.html"], carriers
    # The pages that dropped their own <body> must all still inherit one.
    assert "home.html" in inherited and len(inherited) >= 8, inherited
    # login.html is pre-auth: no netid exists there, so it must not claim one.
    assert neither == ["login.html"], f"pages without data-netid: {neither}"


def test_presentation_passes_the_sanitised_value():
    """The template reads `data_netid`; nothing else may define it."""
    src = (REPO / "app" / "views" / "dashboard.py").read_text()
    assert "data_netid=session_netid(netid)" in src
    assert "from .layout import LAYOUT, WIDGETS, session_netid" in src