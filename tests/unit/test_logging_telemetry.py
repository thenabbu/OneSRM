"""Logging + telemetry regression suite — guards the Oct 2026 PR-B fixes.

Every check here exercises a fix from the logging/telemetry audits:
  * access log: >=400 at WARNING with error=, healthcheck urllib -> DEBUG
  * tick-secret 401 + push-test failed outcome + rate-limit cause lines
  * root logger stays INFO (no library DEBUG chatter), onesrm obeys LOG_LEVEL
  * rotation: TimedRotatingFileHandler configured
  * ntfy alerter: wired, rate-limited, best-effort
  * usage_events: migration + _track() writes, never breaks a request
  * operational event contract: no identifier/credential/endpoint survives in
    stderr, the rotated file or the ntfy body; bounded tracebacks; typed
    helper failure stage; ephemeral request correlation

Offline: no portal calls, no real network (ntfy posts go to a loopback stub,
non-loopback connects are blocked).
"""
import base64
import contextlib
import email.message
import http.server
import io
import json
import logging
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock
from urllib.parse import quote

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
TMP = tempfile.mkdtemp(prefix="osrm-logtel-")
os.environ["DATA_DIR"] = TMP  # test_audit_findings: no test DBs in-tree

from app import app as A          # noqa: E402
from app import logging_setup as LS  # noqa: E402
from _seed import mint_token, seed  # noqa: E402

FAILS = []


TOTAL = [0]  # dynamic — a hardcoded 8 silently mis-reports after any added check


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


# ── access log: WARNING + error= on >=400, DEBUG for healthcheck UA ──
def t_access_log():
    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap()
    logging.getLogger("onesrm.http").addHandler(cap)
    cl = A.app.test_client()
    try:
        r1 = cl.post("/api/login", data="not json", content_type="text/plain")
        assert r1.status_code == 400, r1.status_code
        r2 = cl.get("/definitely-not-a-route")
        assert r2.status_code == 404
        hc = cl.get("/", headers={"User-Agent": "Python-urllib/3.12"})
    finally:
        logging.getLogger("onesrm.http").removeHandler(cap)
    warns = [r for r in records if r.levelno == logging.WARNING and r.getMessage() == "request"]
    kv_err = [r for r in warns if getattr(r, "kv", {}).get("error")]
    assert kv_err, f">=400 request lines must carry error=: {[getattr(r, 'kv', {}) for r in warns]}"
    # fix kv-log-level-gate: log_with_kv() used to bypass isEnabledFor, so the
    # healthcheck's DEBUG-demoted lines still wrote at LOG_LEVEL=INFO.
    deb = [r for r in records if r.levelno == logging.DEBUG]
    assert not deb, f"healthcheck kv lines must be suppressed at INFO: {[getattr(r, 'kv', {}) for r in deb]}"
    assert logging.getLogger("onesrm.portal").getEffectiveLevel() == logging.DEBUG, \
        "onesrm.portal must stay DEBUG at prod INFO (incident recipes read it)"


def t_rate_limit_logged():
    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap()
    logging.getLogger("onesrm.auth").addHandler(cap)
    cl = A.app.test_client()
    orig = A.fetch_attendance
    A.fetch_attendance = lambda n, p, **kw: {"ok": False, "error": "x"}
    A._ip_attempts.clear()  # earlier tests may have burned this IP's budget
    try:
        for _ in range(11):
            cl.post("/api/login", json={"netid": "zz9999", "password": "pw"},
                    content_type="application/json")
    finally:
        A.fetch_attendance = orig
        logging.getLogger("onesrm.auth").removeHandler(cap)
    # contract: the cause line survives, the client IP does not
    hits = [r for r in records if "ip limited" in r.getMessage()]
    assert hits, "per-IP 429 must log a cause line"
    assert all("ip" not in getattr(r, "kv", {}) for r in hits), \
        f"client IP must never be emitted: {[getattr(r, 'kv', {}) for r in hits]}"
    assert any("rid=" in LS._Formatter().format(r) for r in hits), \
        "the refusal must still carry a correlation id"


# ── tick secret 401 ──────────────────────────────────────────────────
def t_tick_auth_logged():
    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap()
    logging.getLogger("onesrm.push").addHandler(cap)
    cl = A.app.test_client()
    try:
        r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "wrong"})
        assert r.status_code == 401, r.status_code
    finally:
        logging.getLogger("onesrm.push").removeHandler(cap)
    hits = [r for r in records if "tick auth failed" in r.getMessage()]
    assert hits, "tick-secret 401 must log a WARNING (7 prod hits were invisible)"


# ── root logger stays INFO; onesrm obeys LOG_LEVEL ─────────────────
def t_root_level():
    src = (REPO / "app" / "logging_setup.py").read_text()
    assert "root.setLevel(logging.INFO)" in src, "root must stay INFO (library DEBUG chatter)"
    assert 'logging.getLogger("onesrm").setLevel' in src, "onesrm.* must obey LOG_LEVEL"


def t_rotation():
    src = (REPO / "app" / "logging_setup.py").read_text()
    assert "TimedRotatingFileHandler" in src, "rotation required (7.2MB unbounded)"
    assert "backupCount=14" in src
    assert "when=\"midnight\"" in src


# ── ntfy alerter: wired, rate-limited, silent-failure safe ──────────
def t_ntfy():
    posts = []

    def _wait_for(n, timeout=2.0):
        # POST runs on a daemon thread (the logging hot path must not block
        # on a slow ntfy) — poll instead of assuming synchronous delivery
        end = time.monotonic() + timeout
        while time.monotonic() < end and len(posts) < n:
            time.sleep(0.01)

    h = LS.NtfyHandler("http://127.0.0.1:1/nonexistent")
    rec = logging.LogRecord("onesrm.test", logging.ERROR, "x", 1, "request", None, None)
    rec.kv = {"route": "/api/push/receipt", "status": 401, "error": "not logged in"}
    with mock.patch.object(urllib.request, "urlopen",
                           side_effect=lambda req, timeout=None: posts.append(req) or mock.Mock()):
        h.emit(rec)
        _wait_for(1)
        h.emit(rec)  # second call inside the 60s window must be dropped
    assert len(posts) == 1, f"ntfy must rate-limit to 1 per 60s (got {len(posts)})"
    body = posts[0].data.decode()
    # the alert must carry the kv cause — an alert saying only "request" is useless
    assert "error=not logged in" in body and "status=401" in body, body
    # alert-fatigue gate: a routine 4xx (WARNING, status<500) must NOT page
    h3 = LS.NtfyHandler("http://127.0.0.1:1/nonexistent")
    rec_w = logging.LogRecord("onesrm.test", logging.WARNING, "x", 1, "request", None, None)
    rec_w.kv = {"route": "/login", "status": 401, "error": "invalid credentials"}
    with mock.patch.object(urllib.request, "urlopen",
                           side_effect=lambda req, timeout=None: posts.append(req) or mock.Mock()):
        h3.emit(rec_w)
        _wait_for(2, timeout=0.1)
    assert len(posts) == 1, f"routine 4xx WARNING must not page (got {len(posts)} posts)"
    # ...but the same WARNING with status=500 (access-log line) pages
    rec_5 = logging.LogRecord("onesrm.test", logging.WARNING, "x", 1, "request", None, None)
    rec_5.kv = {"route": "/", "status": 500, "error": "boom"}
    with mock.patch.object(urllib.request, "urlopen",
                           side_effect=lambda req, timeout=None: posts.append(req) or mock.Mock()):
        h3.emit(rec_5)
        _wait_for(2)
    assert len(posts) == 2, f"5xx must page even at WARNING (got {len(posts)} posts)"
    assert "status=500" in posts[1].data.decode() and "error=boom" in posts[1].data.decode()
    # emit() must never raise when the POST fails, and a failed send must
    # RE-ARM the window (not eat the next 60s of alerts)
    h2 = LS.NtfyHandler("http://127.0.0.1:1/nonexistent")
    with mock.patch.object(urllib.request, "urlopen", side_effect=OSError("ntfy down")):
        h2.emit(rec)  # must not raise
        end = time.monotonic() + 2.0
        while time.monotonic() < end and time.monotonic() - h2._last < 40:
            time.sleep(0.01)
    assert time.monotonic() - h2._last >= 40, \
        f"failed send must re-arm the window (got age {time.monotonic() - h2._last:.1f}s)"
    # wiring is env-gated
    src = (REPO / "app" / "logging_setup.py").read_text()
    assert "NTFY_ALERT_URL" in src


# ── usage_events: table + _track ────────────────────────────────────
def t_usage_events():
    c = A.db()
    c.execute("SELECT 1 FROM usage_events LIMIT 1")  # table exists (migration 12)
    c.execute("DELETE FROM usage_events")  # earlier tests may have tracked events
    c.commit(); c.close()
    A._track("page_view", target="dashboard", user="zz9999")
    A._track("login_ok", detail="123ms", user="zz9999")
    c = A.db()
    rows = c.execute("SELECT event, user, target FROM usage_events WHERE user='zz9999' ORDER BY id").fetchall()
    c.close()
    assert [r[0] for r in rows] == ["page_view", "login_ok"], [dict(r) for r in rows]
    assert rows[0][2] == "dashboard"
    # _track must never raise (telemetry never breaks a request)
    A._track("page_view")  # no user: must still insert with '' ''


def t_usage_env_passthrough():
    src = (REPO / "docker-compose.yml").read_text()
    assert "NTFY_ALERT_URL=${NTFY_ALERT_URL:-}" in src, "compose must pass the alert URL through"
    assert "LOG_LEVEL=${LOG_LEVEL:-INFO}" in src, "compose default must be INFO"


# ── control chars never reach the log line or the ntfy body (audit #16) ──
def t_control_scrub():
    lg = logging.getLogger("onesrm.scrubtest")
    rec = lg.makeRecord(lg.name, logging.INFO, "x", 1,
                        "GET path=/%sFORGED", ("\n0a",), None)
    rec.kv = {"error": "bad\r\x00\x07value"}
    line = LS._Formatter().format(rec)
    assert line.count("\n") == 0, f"one physical line required: {line!r}"
    assert "\\x0a" in line and "FORGED" in line, line
    assert "\\x0d" in line and "\\x00" in line and "\\x07" in line, line
    # ntfy body: same scrub, asserted on the actual POST payload
    posts = []
    h = LS.NtfyHandler("http://127.0.0.1:1/nonexistent")
    rec2 = logging.LogRecord("onesrm.test", logging.ERROR, "x", 1, "request", None, None)
    rec2.kv = {"error": "bad\nFAKE status=200"}
    with mock.patch.object(urllib.request, "urlopen",
                           side_effect=lambda req, timeout=None: posts.append(req) or mock.Mock()):
        h.emit(rec2)
        end = time.monotonic() + 2.0
        while time.monotonic() < end and len(posts) < 1:
            time.sleep(0.01)
    body = posts[0].data.decode()
    assert "\\x0aFAKE" in body and "\nFAKE" not in body, body


# ── non-ASCII X-Push-Tick: bare 401, never a 500 (audit #16) ─────────
def t_tick_nonascii_header():
    old = os.environ.get("PUSH_TICK_SECRET")
    os.environ["PUSH_TICK_SECRET"] = "s3kr3t-tick"
    cl = A.app.test_client()
    try:
        for hdr in ("wro\u00e9ng", "wrong\u2028x", "\uffff"):
            r = cl.post("/internal/push/tick", headers={"X-Push-Tick": hdr})
            assert r.status_code == 401, f"{hdr!r} -> {r.status_code} (want 401, old code gave 500)"
    finally:
        if old is None:
            os.environ.pop("PUSH_TICK_SECRET", None)
        else:
            os.environ["PUSH_TICK_SECRET"] = old


# ── operational event contract: no identifier survives any sink ──────
# Fixtures are assembled at runtime: a literal that reads like an API key in
# the source trips the repo's gitleaks job, and these only need to be unique
# for an absence assertion.
def _fixture(tag, n):
    return "-".join(("n0t", "a", "real", "value", tag, f"{n:04d}"))


NETID = "zz9876"
IP = "10.13.37.99"
TOKEN = _fixture("tok", 3)
PW = _fixture("pass", 7)
COOKIE = _fixture("cook", 11)
ENDPOINT = "https://fcm.googleapis.com/fcm/send/AAAA-secret-capability-9911"
RAWPATH = f"/api/marks/{NETID}?token={TOKEN}"
ENCPATH = f"/api/marks/{quote(NETID, safe='')}"          # %7A%7A9876
ENCTOKEN=quote(TOKEN, safe="")                    # s3cr3t%2Dt0ken-…
B64 = base64.b64encode(f"{COOKIE};{TOKEN}".encode()).decode()


@contextlib.contextmanager
def _no_egress():
    """Fail any connect() that is not loopback — the fixtures stay offline."""
    real = socket.socket.connect

    def guard(sock, addr):
        host = addr[0] if isinstance(addr, tuple) else str(addr)
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"outbound traffic blocked by test: {host}")
        return real(sock, addr)

    with mock.patch.object(socket.socket, "connect", guard):
        yield


def _post_stub():
    """A real loopback HTTP server standing in for ntfy."""
    bodies = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):   # noqa: A002 — stdlib signature
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, bodies


def _wait_posts(bodies, n, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and len(bodies) < n:
        time.sleep(0.01)


def _file_handlers():
    from logging.handlers import TimedRotatingFileHandler
    return [h for h in logging.getLogger().handlers
            if isinstance(h, TimedRotatingFileHandler)]


def t_contract_no_secret_any_sink():
    """Fake identifiers/tokens/endpoints in every position a producer can put
    them: formatted args, logger fields, exception text, an encoded path, an
    upstream error. None may reach stderr, the rotated file or the ntfy POST."""
    root = logging.getLogger()
    buf = io.StringIO()
    cap = logging.StreamHandler(buf)
    cap.setFormatter(LS._Formatter())
    root.addHandler(cap)
    srv, bodies = _post_stub()
    alert = LS.NtfyHandler(f"http://127.0.0.1:{srv.server_port}/alert")
    lg = logging.getLogger("onesrm.contract")
    lg.addHandler(alert)
    try:
        with _no_egress():
            LS.log_with_kv(
                lg, logging.ERROR, "login failed",
                method="POST", route=RAWPATH, status=503, status_class="5xx",
                duration_ms=1200, stage="portal_login", reason="invalid_captcha",
                netid=NETID, ip=IP, path=RAWPATH, token=TOKEN, cookie=COOKIE,
                endpoint=ENDPOINT, blob=B64, password=PW,
                error=f"upstream said token={TOKEN} at {ENDPOINT}")
            for fh in _file_handlers():
                fh.doRollover()          # record #1 -> the rotated file
            LS.log_with_kv(lg, logging.ERROR, "login failed", status=503,
                           route="/api/login", error="invalid credentials")
            try:
                raise RuntimeError(f"cookie={COOKIE} path={ENCPATH} token={ENCTOKEN}")
            except RuntimeError:
                lg.error("scrape failed for %s at %s", NETID, ENCPATH, exc_info=True)
            _wait_posts(bodies, 1)
    finally:
        root.removeHandler(cap)
        lg.removeHandler(alert)
        srv.shutdown()

    live = Path(LS.LOG_FILE).read_text()
    rotated = "".join(p.read_text() for p in sorted(Path(TMP).glob("onesrm.log.*")))
    sinks = {"stderr": buf.getvalue(), "file": live, "rotated": rotated,
             "ntfy": b"".join(bodies).decode()}
    assert bodies, "the local POST stub received no alert"
    assert rotated.strip(), "the rotated file captured nothing (rollover missing)"
    for name, text in sinks.items():
        assert text.strip(), f"{name} captured nothing"
        for secret in (NETID, IP, TOKEN, ENCTOKEN, PW, COOKIE, B64, ENDPOINT,
                       "AAAA-secret-capability", ENCPATH):
            assert secret not in text, f"{name} leaked {secret!r}: {text!r}"
    # ...and the incident is still readable after the redaction
    for text in (sinks["stderr"], sinks["rotated"]):
        assert "method=POST" in text and "route=/api/marks/<redacted>" in text, text
        assert "status=503" in text and "status_class=5xx" in text, text
        assert "duration_ms=1200" in text and "stage=portal_login" in text, text
        assert "reason=invalid_captcha" in text and "redacted=" in text, text
    assert "route=/api/login" in sinks["file"], sinks["file"]


def t_bounded_traceback():
    """Tracebacks keep the class chain + safe locations, never source or text."""
    def inner():
        raise KeyError(f"cookie={COOKIE}")

    def outer():
        try:
            inner()
        except KeyError as e:
            raise RuntimeError(f"token={TOKEN} at {ENDPOINT}") from e

    try:
        outer()
    except RuntimeError as e:
        ei = (type(e), e, e.__traceback__)
    tb = LS._bounded_traceback(ei)
    assert "RuntimeError <- KeyError" in tb, tb
    assert tb.startswith("Traceback (bounded"), tb
    for secret in (TOKEN, COOKIE, ENDPOINT):
        assert secret not in tb, tb
    assert "raise " not in tb, f"source lines must not be emitted: {tb!r}"
    assert "test_logging_telemetry.py:" in tb and " in outer" in tb, tb


def t_helper_stage_distinction():
    """A source outage and a client 4xx are different incidents: stage= says
    which, and neither the URL nor the origin's error text is emitted."""
    from app.helper import http as H
    from app.helper import service as SVC
    url = "https://thehelpers.tech/semesters/3?browse=1"

    def fetch_error(code):
        exc = urllib.error.HTTPError(url, code, "boom", email.message.Message(), None)
        with mock.patch.object(H.urllib.request, "urlopen", side_effect=exc):
            try:
                H.fetch(url, retries=0)
            except H.HelperError as e:
                return e
        raise AssertionError("fetch must raise HelperError")

    outage, client = fetch_error(503), fetch_error(403)
    assert (outage.stage, outage.status) == ("upstream", 503), vars(outage)
    assert (client.stage, client.status) == ("client", 403), vars(client)

    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap()
    logging.getLogger("onesrm.helper").addHandler(cap)
    try:
        with _no_egress():
            for n, err in ((1, outage), (2, client)):
                with mock.patch.object(SVC, "_lookup", side_effect=err):
                    SVC._fetch_subject("thehelpers", {"code": f"CSEN200{n}", "name": "X"})
    finally:
        logging.getLogger("onesrm.helper").removeHandler(cap)
    lines = [LS._Formatter().format(r) for r in records
             if r.getMessage() == "helper fetch failed"]
    assert any("stage=upstream" in l and "http=503" in l for l in lines), lines
    assert any("stage=client" in l and "http=403" in l for l in lines), lines
    assert all("error=HelperError" in l for l in lines), lines
    assert all("thehelpers.tech" not in l and "browse=1" not in l for l in lines), lines


def t_encoded_path_never_logged():
    """A percent-encoded path decodes to the account id — neither form may
    reach the request line; the route shape and status stay."""
    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap()
    logging.getLogger("onesrm.http").addHandler(cap)
    try:
        with _no_egress():
            r = A.app.test_client().get(ENCPATH)
        assert r.status_code == 404, r.status_code
    finally:
        logging.getLogger("onesrm.http").removeHandler(cap)
    lines = [LS._Formatter().format(x) for x in records if x.getMessage() == "request"]
    assert lines, "an unmatched request must still log"
    for line in lines:
        assert NETID not in line and "%7A" not in line.upper(), line
        assert "route=<unmatched>" in line and "status=404" in line, line


def t_request_correlation_id():
    """One ephemeral rid joins a request's lines; no account id is needed."""
    records = []

    class Cap(logging.Handler):
        def emit(self, r):
            records.append(r)

    cap = Cap()
    logging.getLogger("onesrm.http").addHandler(cap)
    try:
        with _no_egress():
            A.app.test_client().get("/definitely-not-a-route")
    finally:
        logging.getLogger("onesrm.http").removeHandler(cap)
    lines = [LS._Formatter().format(r) for r in records if r.getMessage() == "request"]
    assert lines and all("rid=" in l for l in lines), lines
    # cleared after the response: the next direct log carries no stale rid
    assert "rid=" not in LS._Formatter().format(
        logging.LogRecord("onesrm.test", logging.INFO, "x", 1, "plain", None, None))


for name, fn in [
    ("access log: >=400 WARNING+error=, healthcheck suppressed at INFO", t_access_log),
    ("per-IP 429 logs a cause line", t_rate_limit_logged),
    ("tick-secret 401 logs a WARNING", t_tick_auth_logged),
    ("root logger INFO, onesrm obeys LOG_LEVEL", t_root_level),
    ("rotation configured (midnight, 14 kept)", t_rotation),
    ("ntfy alerter: rate-limited, silent-failure safe, env-gated", t_ntfy),
    ("usage_events table + _track writes", t_usage_events),
    ("compose: LOG_LEVEL INFO default + NTFY_ALERT_URL", t_usage_env_passthrough),
    ("control chars scrubbed from log lines + ntfy body", t_control_scrub),
    ("non-ASCII X-Push-Tick -> bare 401, never 500", t_tick_nonascii_header),
    ("contract: no identifier/token/endpoint in stderr, file, rotated file, ntfy",
     t_contract_no_secret_any_sink),
    ("bounded traceback: class chain + locations, no source or exception text",
     t_bounded_traceback),
    ("helper failure stage: source outage vs client 4xx", t_helper_stage_distinction),
    ("percent-encoded path never logged (either form)", t_encoded_path_never_logged),
    ("ephemeral request correlation id, cleared afterwards", t_request_correlation_id),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  logging + telemetry suite")
