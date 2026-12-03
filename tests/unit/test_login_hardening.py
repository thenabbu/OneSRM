"""One runnable check per login-client defect fixed on 2026-11-25.

Covers, offline (`_req` and the pipeline are stubbed — no portal, no NetID):

  1. a WAF/stub page on the login GET is typed `portal_blocked`, told to the
     user truthfully, and does NOT arm the GLOBAL cooldown;
  2. `secureToken` missing/empty is a `markup_changed` hard failure, never a
     POST with "";
  3. `cptoken`'s elapsed part is the judged epoch-shaped value;
  4. `telemetryPayload` is synthesised with load-bearing interaction counters;
  5. the edge filter is identified by RESPONSE HEADERS, not wording, and a
     gzipped body is decoded before parsing;
  6. the success marker is searched in the whole body, not the first 4000 B;
  7. a captcha GET 403 is TERMINAL and a JSON throttle body never reaches
     ddddocr;
  8. a login that never reaches the portal does not spend the per-IP budget.
"""
import base64
import json
import time
import urllib.parse

import pytest

PAGE_BYTES = 15000          # a healthy page is ~15.6 KB
WAF_STUB = (b'<html><head><title>Request Rejected</title></head><body>'
            b'The requested URL was rejected. Please consult with your administrator.'
            b' Your support ID is: 1234567890.</body></html>')

# Populated per test by _wire_modules after conftest's isolated_data_dir.
A = E = H = R = None
BASE = ""


@pytest.fixture(autouse=True)
def _wire_modules(app, monkeypatch):
    """Import app modules after the isolated env is active; no import side effects."""
    global A, E, H, R, BASE
    from app import errors as E
    from app import http_scraper as H
    from app import routes_sync as R

    A = app
    BASE = f"https://{H.PORTAL_HOST}"
    monkeypatch.setattr(A, "solve_captcha_b64", lambda _b64: "ab12")
    monkeypatch.setenv("SYNC_QUEUE_WAIT_S", "0")


def _page(secure="sec-abc123", extra=""):
    """A healthy youLogin.jsp body: every token _prepare parses."""
    return ("<html><script>nonce : 'n0nce';</script>"
            "<script>domainFieldName = 'dtoken_1'; captchaFieldName = 'cptoken_1';"
            " randomDelimiter = '313c';</script>"
            '<input type="hidden" name="ph_09e48175" value="">'
            + (f'<input type="hidden" name="secureToken" value="{secure}">'
               if secure is not None else "")
            + '<img id="secure_captcha" data-src="/srmiststudentportal/SCaptchaServlet?ts=1">'
            + extra + "</html>").encode()


def _prepare(page_body, captcha=None, calls=None, page=None, sentinel=None, hdrs=None):
    """Run the real _prepare over a stubbed _req; return (result, calls).

    `page` raises instead of returning the page, so a 4xx on the PAGE GET can
    be exercised. `hdrs` is the RESPONSE header set the page GET answers with
    (the edge filter is identified by headers, not by body wording). When
    `sentinel` is given, assert the SAME opener object reaches the page GET,
    the captcha GET and the POST — one cookie jar is what keeps
    JSESSIONID/secureToken in one session.
    """
    calls = [] if calls is None else calls
    openers = []
    orig = H._req

    def fake(opener, url, _headers, data=None, timeout=25, hdrs_out=None):
        calls.append(url)
        openers.append(opener)
        if hdrs_out is not None and hdrs is not None and "SCaptchaServlet" not in url:
            hdrs_out.update(hdrs)
        if "SCaptchaServlet" in url:
            if isinstance(captcha, Exception):
                raise captcha
            return url, (captcha if captcha is not None else b"\x89PNG\r\n\x1a\nfake")
        if isinstance(page, Exception):
            raise page
        return url, page_body

    H._req = fake
    try:
        res = H._prepare(sentinel, BASE, {})
        if sentinel is not None:
            assert openers and all(o is sentinel for o in openers), \
                f"page GET, captcha GET and POST must share one opener/jar: {openers}"
        return res, calls
    finally:
        H._req = orig


def _http_error(status, body=b"", headers=None):
    """A real urllib HTTPError, as the opener raises it — body readable once."""
    import email.message
    import io
    import urllib.error
    hdrs = email.message.Message()
    for key, value in (headers or {}).items():
        hdrs[key] = value
    return urllib.error.HTTPError(f"{BASE}/x", status, "Forbidden", hdrs,
                                  io.BytesIO(body))


def _post(body, ctx_over=None, helpers=None, opener=None, hdrs=None):
    """Run the real _post_login classifier over a canned response body."""
    seen = {}
    orig = H._req

    def fake(_opener, url, _headers, data=None, timeout=25, hdrs_out=None):
        seen["url"] = url
        seen["opener"] = _opener
        seen["fields"] = urllib.parse.parse_qs(data.decode(), keep_blank_values=True) if data else {}
        if hdrs_out is not None and hdrs is not None:
            hdrs_out.update(hdrs)
        return url, body.encode() if isinstance(body, str) else body

    H._req = fake
    ctx = {"t0": time.monotonic() - 22, "hp": "ph_x", "dfield": "dtoken_1",
           "cfield": "cptoken_1", "rdelim": "313c", "ocr": "ab12",
           "page_len": PAGE_BYTES, "secure": "sec"}
    ctx.update(ctx_over or {})
    if helpers is None:
        helpers = {"portal_fail_once": lambda: (_ for _ in ()).throw(
            AssertionError("this branch must not arm the global cooldown"))}
    try:
        return H._post_login(opener, ctx, "zzhard", "pw", BASE, {}, helpers, None, attempt=1), seen
    finally:
        H._req = orig


def _reset():
    """Clear every gate that could refuse a sync before calling the pipeline."""
    A._portal_attempts.clear()
    A._portal_attempts_auth.clear()
    A._portal_attempts_pf.clear()
    A._portal_ip.clear()
    A._login_attempts.clear()
    A._ip_attempts.clear()
    A._portal_ok()


def _pipeline_raises(exc):
    """fetch_attendance with H.fetch raising `exc`; returns (res, fails_before)."""
    orig = H.fetch
    H.fetch = lambda *a, **k: (_ for _ in ()).throw(exc)
    A._portal_ok()
    try:
        return A.fetch_attendance("zzhard1", "pw")
    finally:
        H.fetch = orig


# ── 1. WAF stub: typed, honest, and it must not pause every account ─────────
def test_waf_stub_is_typed_blocked():
    with pytest.raises(H.PortalBlocked) as excinfo:
        _prepare(WAF_STUB)
    assert excinfo.value.kind == "portal_blocked", excinfo.value.kind
    assert excinfo.value.arms_breaker is False, \
        "a stub page must never arm the global cooldown"
    assert str(excinfo.value).startswith("portal_blocked: "), str(excinfo.value)

    with pytest.raises(H.PortalBlocked):
        _prepare(b"<html>maintenance</html>")

    challenge = (b"<html><script>window[\"bobcmn\"]=\"1011111/TSPD/\"</script>" + b" " * 4900 +
                 b"</html>")
    with pytest.raises(H.PortalBlocked) as excinfo:
        _prepare(challenge)
    assert excinfo.value.arms_breaker is False, \
        "a challenge page must never arm the global cooldown"
    assert "challenge" in str(excinfo.value), str(excinfo.value)

    ctx, _ = _prepare(_page())
    assert ctx["secure"] == "sec-abc123", ctx


def test_blocked_kind_is_503_and_message_is_honest():
    assert E.KIND_STATUS["portal_blocked"] == 503
    assert E.KIND_STATUS["portal_throttled"] == 503
    _reset()
    res = _pipeline_raises(H.PortalBlocked("portal_blocked: edge filter answered 245B"))
    assert res["kind"] == "portal_blocked", res
    assert "blocked" in res["error"], res
    for wrong in ("not responding", "rate-limiting"):
        assert wrong not in res["error"], f"blocked page must not be sold as {wrong!r}: {res}"
    assert A.portal_health.consecutive_fails == 0, \
        "one WAF stub must not count towards the GLOBAL cooldown"


# ── 2. secureToken is load-bearing: hard-fail, never POST "" ────────────────
@pytest.mark.parametrize("page", [_page(secure=None), _page(secure="")],
                         ids=["missing", "empty"])
def test_secure_token_is_required(page):
    with pytest.raises(H.HttpScraperError) as excinfo:
        _prepare(page)
    assert excinfo.value.kind == "markup_changed", excinfo.value.kind
    assert excinfo.value.arms_breaker is False, "markup drift is not a portal outage"
    assert "secureToken" in str(excinfo.value), str(excinfo.value)


# ── 3. cptoken: the shape the portal JUDGES (measured 2026-11-26) ────────────
def test_cptoken_elapsed_is_the_judged_epoch_shape():
    t0 = time.monotonic() - 22
    (action, err), seen = _post("<html>no marker</html>", ctx_over={"t0": t0})
    raw = base64.b64decode(seen["fields"]["cptoken_1"][0]).decode()
    elapsed, count = raw.split("313c")
    assert int(count) == H._telemetry_interactions() == H._TEL_CLICKS + H._TEL_KEYS, (
        f"cptoken interaction total must be CLICKS+KEYS=26 (the judged value), "
        f"got {count!r} in {raw!r}")
    assert int(time.time() - t0) >= 1795579000, int(time.time() - t0)
    assert elapsed == str(max(5, int(time.time() - t0))), raw
    assert int(elapsed) >= 1795579000, (
        f"cptoken elapsed must be the epoch shape, got {elapsed!r} — "
        f"a ~22 s 'seconds on page' value is silently discarded by the portal")
    assert err["kind"] == "portal_blocked", err


# ── 4. telemetryPayload carries the blob the portal actually judges ─────────
def test_telemetry_payload_is_the_judged_blob():
    (_action, _err), seen = _post("<html>no marker</html>")
    raw = seen["fields"]["telemetryPayload"][0]
    assert raw, "an empty telemetryPayload is discarded before the password is checked (E1)"
    blob = json.loads(base64.b64decode(raw))
    for key in ("startTime", "currentDomain", "timezoneOffset", "platform",
                "userAgent", "mouseClicks", "mouseMovements", "keystrokeCount",
                "typingSpeedMs", "canvasHash", "submitTime", "timeOnPageMs"):
        assert key in blob, f"telemetryPayload lost {key!r}: {sorted(blob)}"
    assert (blob["mouseClicks"], blob["mouseMovements"], blob["keystrokeCount"],
            blob["typingSpeedMs"]) == (4, 7, 22, 6108), blob
    assert blob["submitTime"] - blob["startTime"] == blob["timeOnPageMs"], blob
    assert 1200 <= blob["timeOnPageMs"] <= 10000, blob


# ── 6. success marker past the old 4000 B window ────────────────────────────
def test_success_marker_beyond_4000_bytes():
    (action, err), _ = _post("<html>" + "x" * 5000 + "HRDSystem.jsp</html>")
    assert (action, err) == ("ok", None), (action, err)


# ── 6b. silent rejection: honest kind, no global cooldown ───────────────────
def test_silent_rejection_does_not_arm():
    box = {"n": 0}
    (_action, err), _ = _post(
        "<html>login page, no error text</html>",
        helpers={"portal_fail_once": lambda: box.__setitem__("n", box["n"] + 1)})
    assert err["kind"] == "portal_blocked", err
    assert "rate-limiting" not in err["error"] and "not responding" not in err["error"], err
    assert box["n"] == 0, "a discarded login request must not arm the global cooldown"


def test_untouched_page_is_discard_not_breaker():
    """The E8 shape: 200, 15,597 B, zero alert blocks, byte-identical page."""
    page = _page().decode().ljust(15597)
    assert H._portal_alert(page) == "", "the fixture must carry no alert block"
    box = {"n": 0}
    (_action, err), _ = _post(
        page, ctx_over={"page_len": len(page)},
        helpers={"portal_fail_once": lambda: box.__setitem__("n", box["n"] + 1)})
    assert err["kind"] == "portal_blocked", err
    assert "NetID" not in err["error"] and "rate-limiting" not in err["error"], err
    assert box["n"] == 0, "a captcha rejection must not arm the breaker"


# ── 7. captcha 4xx is terminal; only transport faults retry ─────────────────
def test_captcha_403_is_terminal():
    calls = []
    throttle = H.PortalHttpError(
        403, retry_after=60,
        body=b'{"error":"Too many requests. Please try again later."}')
    with pytest.raises(H.PortalThrottled) as excinfo:
        _prepare(_page(), captcha=throttle, calls=calls)
    assert excinfo.value.kind == "portal_throttled", excinfo.value.kind
    assert excinfo.value.retry_after == 60, "Retry-After must be carried through"
    assert excinfo.value.arms_breaker is False
    assert sum("SCaptchaServlet" in u for u in calls) == 1, \
        f"a 4xx must not be retried (saw {calls})"
    assert not any("LoginServlet" in u for u in calls), "no POST may be built after a 403"


def test_captcha_retry_only_for_transport():
    calls = []
    with pytest.raises(H.HttpScraperError) as excinfo:
        _prepare(_page(), captcha=H.HttpScraperError("transport: reset"), calls=calls)
    assert excinfo.value.kind == "portal_down", excinfo.value.kind
    assert sum("SCaptchaServlet" in u for u in calls) == 2, "transport keeps ONE retry"


def test_captcha_json_body_is_throttle_not_captcha():
    with pytest.raises(H.PortalThrottled) as excinfo:
        _prepare(_page(), captcha=b'{"error":"Too many requests. Try later."}')
    assert excinfo.value.kind == "portal_throttled", excinfo.value.kind


def test_throttled_and_markup_kinds_end_to_end():
    _reset()
    res = _pipeline_raises(H.PortalThrottled("captcha endpoint answered 403", retry_after=90))
    assert res["kind"] == "portal_throttled", res
    assert res.get("retry_after") == 90, res
    for wrong in ("invalid credentials", "not responding", "rate-limiting"):
        assert wrong not in res["error"], f"throttle must not read as {wrong!r}: {res}"
    assert A.portal_health.consecutive_fails == 0, "a 403 is not an outage"
    _reset()
    res = _pipeline_raises(H.HttpScraperError("login form missing secureToken",
                                             kind="markup_changed", arms_breaker=False))
    assert res["kind"] == "markup_changed", res
    assert A.portal_health.consecutive_fails == 0


# ── 8. per-IP budget: only attempts that reach the portal spend it ──────────
def test_ip_budget_charge_rules():
    assert R._ip_attempt_counts({"ok": False, "kind": "busy"}) is False
    assert R._ip_attempt_counts({"ok": False, "kind": "portal_cooldown"}) is False
    assert R._ip_attempt_counts({"ok": False, "kind": "rate_limited"}) is False
    assert R._ip_attempt_counts({"ok": False, "kind": "portal_off"}) is False
    assert R._ip_attempt_counts({"ok": False, "kind": "bad_credentials"}) is True
    assert R._ip_attempt_counts({"ok": False, "kind": "portal_throttled"}) is True
    assert R._ip_attempt_counts({"ok": True}) is True

    ip = "203.0.113.9"
    A._ip_attempts.pop(ip, None)
    for _ in range(15):
        assert A._admit_ip(ip) is True
    assert not A._ip_attempts.get(ip), "check-only admission must not spend a token"
    for _ in range(10):
        A._charge_ip(ip)
    assert A._admit_ip(ip) is False, "10 real attempts must exhaust the hour"
    assert A._check_ip_rate("198.51.100.7") is not None
    A._ip_attempts.clear()


def test_login_route_charges_only_reached_attempts():
    _reset()
    ip = "127.0.0.1"
    A._ip_attempts.pop(ip, None)
    client = A.app.test_client()
    orig = R.fetch_attendance
    try:
        R.fetch_attendance = lambda *a, **k: A.sync_error(
            "busy", "Sync in progress. Try again in about a minute.")
        response = client.post("/api/login", json={"netid": "zzhard2", "password": "pw"})
        assert response.status_code == 503, response.status_code
        assert not A._ip_attempts.get(ip), "a pre-flight rejection must be free"

        R.fetch_attendance = lambda *a, **k: A.sync_error(
            "bad_credentials", "invalid credentials — check your NetID/password")
        response = client.post("/api/login", json={"netid": "zzhard2", "password": "pw"})
        assert response.status_code == 401, response.status_code
        assert len(A._ip_attempts.get(ip, [])) == 1, "a real attempt must charge"
    finally:
        R.fetch_attendance = orig
        A._ip_attempts.pop(ip, None)


THROTTLE_BODY = b'{"error":"Too many requests. Please try again later."}'


@pytest.mark.parametrize("body,retry_after_header,kind,retry_after,why", [
    (b"", None, "portal_blocked", None,
     "0 B = session rejected, not a throttle"),
    (THROTTLE_BODY, 60, "portal_throttled", 60,
     "JSON body + header = the real throttle"),
    (THROTTLE_BODY, None, "portal_throttled", None,
     "no Retry-After = None, never a fabricated 60"),
], ids=["empty-body", "json-with-retry-after", "json-no-retry-after"])
def test_captcha_4xx_is_classified_by_body_not_status(body, retry_after_header,
                                                     kind, retry_after, why):
    err = H.PortalHttpError(403, retry_after=retry_after_header, body=body)
    calls = []
    try:
        _prepare(_page(), captcha=err, calls=calls)
        raise AssertionError(f"a captcha 4xx must abort the attempt ({why})")
    except H.PortalThrottled as exc:
        assert kind == "portal_throttled", f"{why} — but got throttled: {exc}"
        assert exc.retry_after == retry_after, \
            f"{why}: retry_after must be {retry_after!r}, got {exc.retry_after!r}"
    except H.PortalBlocked as exc:
        assert kind == "portal_blocked", f"{why} — but got blocked: {exc}"
        assert exc.retry_after is None, f"{why}: a blocked response has no window, {exc.retry_after!r}"
        assert exc.arms_breaker is False
        low = str(exc).lower()
        assert "throttl" not in low and "rate" not in low, \
            f"a session rejection must not be sold as a throttle: {exc}"
        assert "session" in low and "cookie" in low, \
            f"the message must name the session/cookie cause: {exc}"
    assert sum("SCaptchaServlet" in u for u in calls) == 1, f"no retry after a 4xx ({why})"
    assert not any("LoginServlet" in u for u in calls), f"no POST after a 4xx ({why})"


def test_captcha_403_body_is_carried_by_req():
    """The discriminator must survive _req: the body is read and carried."""
    class _Opener:
        def __init__(self, err):
            self.err = err

        def open(self, _req, timeout=None):
            raise self.err

    throttle = b'{"error":"Too many requests."}'
    for body in (b"", throttle):
        with pytest.raises(H.PortalHttpError) as excinfo:
            H._req(_Opener(_http_error(403, body)), f"{BASE}/x", {})
        assert excinfo.value.status == 403, excinfo.value.status
        assert excinfo.value.body == body, f"body discarded: {excinfo.value.body!r} != {body!r}"


def test_http_error_body_read_failure_is_tolerated():
    """A body we cannot read must not crash the error path — it becomes empty."""
    class _Opener:
        def open(self, _req, timeout=None):
            err = _http_error(403, b"x")

            def _boom(n=-1):
                raise OSError("connection reset while reading the error body")

            err.read = _boom
            raise err

    with pytest.raises(H.PortalHttpError) as excinfo:
        H._req(_Opener(), f"{BASE}/x", {})
    assert excinfo.value.status == 403 and excinfo.value.body == b"", \
        (excinfo.value.status, excinfo.value.body)


def test_page_get_4xx_does_not_arm_breaker():
    """A WAF answers the PAGE GET with 4xx: not an outage, never a throttle."""
    _reset()
    with pytest.raises(H.PortalHttpError) as excinfo:
        _prepare(_page(), page=H.PortalHttpError(403))
    assert excinfo.value.kind == "portal_blocked", excinfo.value.kind
    assert excinfo.value.arms_breaker is False
    res = _pipeline_raises(H.PortalHttpError(403))
    assert res["kind"] == "portal_blocked", res
    for wrong in ("throttl", "not responding", "rate-limiting"):
        assert wrong not in res["error"], f"a page-GET 403 must not read as {wrong!r}: {res}"
    assert A.portal_health.consecutive_fails == 0, \
        "a 4xx on the page GET must not count towards the GLOBAL cooldown"
    assert H.PortalHttpError(503).arms_breaker is True


def test_one_opener_across_page_captcha_and_post():
    """One opener, so one JSESSIONID/secureToken across page, captcha and POST."""
    sentinel = object()
    page, calls = _prepare(_page(), sentinel=sentinel)
    assert page["secure"] == "sec-abc123", page
    assert any("youLogin.jsp" in u for u in calls), calls
    assert any("SCaptchaServlet" in u for u in calls), calls
    (_action, _err), seen = _post("ok", opener=sentinel,
                                  helpers={"portal_fail_once": lambda: None})
    assert seen["opener"] is sentinel, "the POST must reuse the login's opener/jar"


# ── 9. the edge filter is identified by HEADERS, not by its wording ─────────
EDGE_HDRS = {"X-Frame-Options": "SAMEORIGIN", "Content-Type": "text/html"}
PORTAL_HDRS = {"Server": "Apache/2.4.58 (Ubuntu)", "X-Frame-Options": "DENY"}
REWORDED_STUB = (b"<html><head><title>Access Denied</title></head><body>"
                 b"<h1>Access Denied</h1><p>Your request was blocked by the "
                 b"security policy of this server. Incident 8812.</p>"
                 + b" " * 1400 + b"</body></html>")


def test_block_page_is_classified_by_headers_not_words():
    for body in (WAF_STUB, REWORDED_STUB):
        with pytest.raises(H.PortalBlocked) as excinfo:
            _prepare(body, hdrs=EDGE_HDRS)
        assert excinfo.value.kind == "portal_blocked", excinfo.value.kind
        assert excinfo.value.arms_breaker is False, \
            "an edge answer must never arm the global cooldown"
        assert "edge filter" in str(excinfo.value), f"the cause must be named: {excinfo.value}"

    with pytest.raises(H.PortalBlocked) as excinfo:
        _prepare(WAF_STUB, hdrs={"X-Frame-Options": "SAMEORIGIN"})
    assert "SAMEORIGIN" in str(excinfo.value), str(excinfo.value)

    ctx, _ = _prepare(_page(), hdrs=PORTAL_HDRS)
    assert ctx["secure"] == "sec-abc123", ctx

    _reset()
    with pytest.raises(H.PortalBlocked) as excinfo:
        _prepare(WAF_STUB, hdrs=EDGE_HDRS)
    res = _pipeline_raises(excinfo.value)
    assert res["kind"] == "portal_blocked", res
    assert A.portal_health.consecutive_fails == 0, \
        "one edge stub must not pause every account"

    box = {"n": 0}
    (_a, err), _ = _post(
        REWORDED_STUB.decode(), hdrs=EDGE_HDRS,
        helpers={"portal_fail_once": lambda: box.__setitem__("n", box["n"] + 1)})
    assert err["kind"] == "portal_blocked", err
    assert "not responding" not in err["error"] and "credentials" not in err["error"], err
    assert box["n"] == 0, "a POST-side stub must not arm the global cooldown"


# ── 10. a gzipped body is decoded, never parsed as mojibake ─────────────────
def _resp(body, headers=None):
    """A minimal urllib response: .read(65536) chunks, .url, .status, headers."""
    class _R:
        url = f"{BASE}/x"
        status = 200

        def __init__(self):
            self.headers = dict(headers or {})
            self._left = body

        def read(self, n=-1):
            if n is None or n < 0:
                out, self._left = self._left, b""
                return out
            out, self._left = self._left[:n], self._left[n:]
            return out
    return _R()


def test_gzipped_page_is_decoded_before_parsing():
    """A 3,522 B body is the healthy 15,597 B page gzipped — not a challenge."""
    import gzip
    plain = _page()
    wire = gzip.compress(plain)
    assert wire[:2] == b"\x1f\x8b" and len(wire) < len(plain), (len(wire), len(plain))

    class _Opener:
        def open(self, _req, timeout=None):
            return _resp(wire, {"Content-Encoding": "gzip"})

    _u, body = H._req(_Opener(), f"{BASE}/x", {})
    assert body == plain, f"gzip body not decoded: {body[:8]!r}"

    class _Plain:
        def open(self, _req, timeout=None):
            return _resp(plain)

    _u, body = H._req(_Plain(), f"{BASE}/x", {})
    assert body == plain, "identity body must pass through unchanged"

    with pytest.raises(H.HttpScraperError):
        _prepare(wire)