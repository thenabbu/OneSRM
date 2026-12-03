"""CAPTCHA dataset capture — success/ and failed/ folders, plus the solver fix.

The contract that matters:
  * an ACCEPTED login writes <success>/<correct ocr>.<ext>
  * a portal-judged WRONG read writes <failed>/<what ddddocr said>.<ext>
  * anything that is not a captcha verdict (wrong password, rate limit,
    expired, empty OCR) writes NOTHING to failed/ — that label would be a lie
  * nothing at all is written outside a scrape scope

Offline: temp DATA_DIR, no portal, no network.
"""
import base64
import os
import shutil

import pytest

from app import captcha_dataset as cds
from app.captcha import sanitize_captcha

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


@pytest.fixture(autouse=True)
def _recording_scope(monkeypatch):
    cds._seen.clear()
    shutil.rmtree(cds.dataset_dir(), ignore_errors=True)
    monkeypatch.setenv("CAPTCHA_DATASET", "1")
    cds.begin()
    yield
    cds.clear()


def _names(folder):
    d = cds.dataset_dir(folder)
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


# ── success folder ──────────────────────────────────────────────────────────
def test_success_named_by_correct_ocr():
    cds.offer(PNG, "aywbmn")
    assert _names("success") == [], "staging alone must not write"
    cds.commit()
    assert _names("success") == ["aywbmn.png"], _names("success")
    with open(os.path.join(cds.dataset_dir("success"), "aywbmn.png"), "rb") as f:
        assert f.read() == PNG, "stored bytes must be the exact portal image"


def test_success_does_not_touch_failed():
    cds.offer(PNG, "good12")
    cds.commit()
    assert _names("failed") == [], "a success must never write a failed sample"


# ── failed folder ───────────────────────────────────────────────────────────
def test_reject_named_by_ddddocr_read():
    cds.offer(PNG, "vs9jnr")     # what the solver returned
    cds.reject()
    assert _names("failed") == ["vs9jnr.png"], _names("failed")
    assert _names("success") == [], "a reject must never write a success sample"


def test_later_attempt_replaces_earlier():
    """attempt 1 rejected, attempt 2 accepted: each lands in its own folder
    with its OWN answer, never the first attempt's name in the wrong place."""
    cds.offer(PNG, "wrong1")
    cds.reject()
    cds.offer(PNG + b"x", "right2")
    cds.commit()
    assert _names("failed") == ["wrong1.png"], _names("failed")
    assert _names("success") == ["right2.png"], _names("success")


def test_same_bytes_deduped_per_folder():
    cds.offer(PNG, "aaaaaa")
    cds.reject()
    cds.reject()
    assert len(_names("failed")) == 1, _names("failed")


def test_disabled_writes_nothing(monkeypatch):
    monkeypatch.delenv("CAPTCHA_DATASET", raising=False)
    cds.begin()
    cds.offer(PNG, "zzzzzz")
    cds.commit()
    cds.offer(PNG, "zzzzzz")
    cds.reject()
    assert not os.path.exists(cds.dataset_dir()), "toggle off must write nothing"


def test_no_scope_no_write():
    """A preflight solved for a visitor who never submits: no scope -> nothing."""
    cds.clear()
    cds.offer(PNG, "nosave")
    cds.commit()
    cds.offer(PNG, "nosave")
    cds.reject()
    assert not os.path.exists(cds.dataset_dir()), "uncertified captcha must never be written"


def test_path_separator_defused():
    cds.offer(PNG, "../../etc/passwd")
    cds.commit()
    names = _names("success")
    # '.' and '/' are not in the whitelist, so they are DROPPED — the name can
    # neither escape the folder nor look like a path.
    assert names == ["etcpasswd.png"], names
    assert os.path.dirname(os.path.join(cds.dataset_dir("success"), names[0])) == cds.dataset_dir("success")


def test_untrusted_ext_is_not_a_path():
    """`ext` is caller-supplied too (POST /internal/captcha): it must end up as
    a known suffix inside the folder, never as path syntax the join could eat."""
    p = cds.write(PNG + b"ext-probe", "qw12er", ext="../../evil.png", folder="success")
    assert p is not None, "an unknown ext must fall back to png, not refuse the write"
    assert os.path.dirname(p) == cds.dataset_dir("success"), p
    assert p.endswith(".png"), p


# ── the solver fix ──────────────────────────────────────────────────────────
def test_sanitize_strips_unissued_glyphs():
    assert sanitize_captcha("vs9jn+") == "vs9jn", "a '+' can never be a portal character"
    assert sanitize_captcha("ab.cd ") == "abcd"
    assert sanitize_captcha("AbC123") == "AbC123", "case must survive — the portal accepts it"
    assert sanitize_captcha("") == ""


# ── the regression that shipped broken: HTTP path never opened a scope ──────
def test_http_login_path_opens_a_scope():
    """INCIDENT: begin() lived only in scraper._do_login (the Playwright
    fallback), so prod — which runs the pure-HTTP pipeline — staged nothing and
    every real login wrote zero files while returning ok:true.

    The guard: _login must open a scope, so an offer right after it lands.
    """
    import inspect

    from app import http_scraper
    src = inspect.getsource(http_scraper._login)
    assert "captcha_dataset.begin()" in src, (
        "http_scraper._login must open a captcha_dataset scope — without it the "
        "pipeline capture silently writes nothing (this is the bug that shipped)")
    # and the loop that calls _prepare must run INSIDE that scope, i.e. begin()
    # appears before the retry loop in source order.
    assert src.index("captcha_dataset.begin()") < src.index("for attempt in range"), (
        "begin() must precede the captcha retry loop, or each attempt's staged "
        "pair is dropped before _post_login can judge it")


def test_offer_outside_scope_is_noop():
    """The inverse control: with no scope, staging must do nothing. Together
    with the test above this proves the guard is load-bearing, not decorative."""
    cds.clear()                     # no scope
    cds.offer(PNG, "ghost1")
    cds.commit()
    cds.reject()
    assert not os.path.exists(cds.dataset_dir()), "no scope -> nothing written"


# ── the route ───────────────────────────────────────────────────────────────
def test_route_auth_fails_closed(app, monkeypatch):
    from _seed import seed
    seed()
    monkeypatch.setenv("CAPTCHA_SECRET", "s3cret")
    cl = app.app.test_client()
    assert cl.get("/internal/captcha").status_code == 401
    assert cl.get("/internal/captcha", headers={"X-Captcha-Token": "nope"}).status_code == 401
    r = cl.get("/internal/captcha", headers={"X-Captcha-Token": "s3cret"})
    assert r.status_code == 200, r.data
    assert "success" in r.get_json() and "failed" in r.get_json(), r.get_json()


def test_route_writes_into_the_named_folder(app, monkeypatch):
    from _seed import seed
    seed()
    monkeypatch.setenv("CAPTCHA_SECRET", "s3cret")
    h = {"X-Captcha-Token": "s3cret"}
    cl = app.app.test_client()
    # a distinct image per call: write() dedupes identical bytes per folder
    img2 = PNG + b"route-test"
    r = cl.post("/internal/captcha", headers=h,
                json={"image_b64": base64.b64encode(img2).decode(),
                      "text": "qqww12", "folder": "failed"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert os.path.basename(os.path.dirname(r.get_json()["path"])) == "failed"

    assert cl.post("/internal/captcha", headers=h,
                   json={"image_b64": "aGk=", "text": "x", "folder": "nope"}).status_code == 400
    assert cl.post("/internal/captcha", headers=h,
                   json={"image_b64": "aGk=", "text": "x", "ext": "sh"}).status_code == 400
    assert cl.post("/internal/captcha", headers=h, json={"text": "x"}).status_code == 400