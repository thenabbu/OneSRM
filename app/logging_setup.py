"""Structured logging setup for OneSRM.

Call once at startup:
    from logging_setup import setup_logging
    setup_logging()

Log format:
    2026-09-22T16:00:00 INFO onesrm.http request method=GET route=/api/marks
    status=200 status_class=2xx duration_ms=45 rid=3f9a1c02

Every sink — stderr, the rotating file and the ntfy alerter — renders a record
through _render(), so the three can never disagree about what is safe to emit.
"""
import contextvars
import logging
import os
import re
import secrets
import sys
import threading
import time
import urllib.request
from urllib.parse import unquote

LOG_DIR = os.environ.get("DATA_DIR", "/app/data")
LOG_FILE = os.path.join(LOG_DIR, "onesrm.log")
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

# ── Operational event contract ───────────────────────────────────────
# An operational line is read by an operator and pushed to a phone by ntfy; it
# is not a copy of the request. Account identifiers, client IPs, raw paths and
# query strings, bodies, credentials/tokens/cookies, notification endpoints and
# a helper's own error text add nothing an operator can act on, and one
# screenshot of onesrm.log then leaks a student's account.
#
# RULE: numbers are safe. A string is kept only when its FIELD NAME is
# allowlisted below and its value passes that kind's sanitiser. Anything else
# is dropped and counted as redacted=<n>, so a producer regression shows up as
# a number instead of silence.
_REDACTED = "<redacted>"
MAX_MSG = 200          # one message, after redaction
MAX_FIELD = 120        # one field value
MAX_ALERT = 400        # ntfy body (ntfy rejects long bodies)

_SLUG = re.compile(r"[A-Za-z0-9_.:\-]{1,48}")
_ROUTE = re.compile(r"(/[A-Za-z0-9_/<>\-.:]{0,63}|<unmatched>)")
_CLOCK = re.compile(r"[0-9]{1,2}:[0-9]{2}")

# name -> kind. "text" is the only kind that carries free text, and it goes
# through _redact_text() first. A string field not listed here is dropped.
_FIELDS = {
    "event": "slug", "level": "slug", "method": "slug", "route": "route",
    "status_class": "slug", "stage": "slug", "reason": "slug",
    "outcome": "slug", "mode": "slug", "status": "slug", "source": "slug",
    "redacted": "slug", "rid": "slug", "starts": "clock",
    "error": "text", "code": "text", "ev": "text", "columns": "text",
}

# key=value pairs whose value is never emitted, in a message or a field.
_SECRET_PAIR = re.compile(
    r"\b(netid|user|username|email|ip|addr|remote|path|query|qs|url|uri|href|"
    r"endpoint|host|body|payload|cookie|cookies|token|secret|password|passwd|"
    r"pwd|nonce|csrf|authorization|auth|session|creds|credential|key|sig|"
    r"signature|device_code|code_verifier)\s*=\s*\S+", re.I)
# SRM NetIDs are 2-3 letters + 4 digits (ng2776, ra2511028…). Redacted even
# when a producer forgot the `netid=` label (app/scraper.py's login line did).
_NETID = re.compile(r"\b[a-z]{2,3}\d{4}\b")
_URL = re.compile(r"\b(https?)://([^/\s'\"<>]+)\S*", re.I)
def _url_host(m):
    return f"{m.group(1)}://{m.group(2)}/{_REDACTED}"


def _is_ipv4(tok):
    parts = tok.split(".")
    return len(parts) == 4 and all(p.isdigit() and len(p) <= 3 for p in parts)


def _opaque_tokens(text):
    """A linear scan, not a regex: the text is attacker-influenced, and a
    backtracking `\\S*[@%]\\S*` on a long run of '%' is a polynomial ReDoS
    (CodeQL py/polynomial-redos). Prose, clock values and key=value pairs pass;
    an email, a percent-encoded value, an IP literal or a 12+ character
    machine-shaped run becomes <redacted>.
    """
    out = []
    for tok in text.split(" "):
        if "=" in tok:                       # key=value pairs are handled above
            out.append(tok)
        elif ("@" in tok or "%" in tok or _is_ipv4(tok)
              or (len(tok) >= 12 and any(ch.isdigit() for ch in tok))):
            out.append(_REDACTED)
        else:
            out.append(tok)
    return " ".join(out)


def _redact_text(value):
    """Bounded, identifier-free text: URLs keep only their host."""
    s = unquote(str(value))      # a percent-encoded secret is still the secret
    s = _URL.sub(_url_host, s)
    s = _SECRET_PAIR.sub(lambda m: m.group(1) + "=" + _REDACTED, s)
    s = _NETID.sub(_REDACTED, s)
    s = _opaque_tokens(s)
    return s[:MAX_MSG]


def _scrub(s):
    """Escape control chars and line separators (audit run-1 #16).

    request.path carries PERCENT-DECODED bytes, so %0a/%0d/%00 in any logged
    path or message used to write raw newlines/controls into onesrm.log
    (forged log lines) and into the ntfy alert body (spoofed operator
    notifications). \\xNN keeps the byte visible for forensics without
    letting it break the line. Applies to the message and every kv value;
    real traceback newlines are appended AFTER scrubbing and stay intact.
    """
    out = []
    for ch in s:
        o = ord(ch)
        if o < 0x20 or 0x7f <= o <= 0x9f or o in (0x2028, 0x2029):
            out.append(f"\\x{o:02x}" if o <= 0xff else f"\\u{o:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _sanitise(kind, value):
    s = _redact_text(value).strip()
    if kind == "route":
        s = s.split("?", 1)[0]
        return s if _ROUTE.fullmatch(s) else None
    if kind == "slug":
        return s if _SLUG.fullmatch(s) else None
    if kind == "clock":
        return s if _CLOCK.fullmatch(s) else None
    return s[:MAX_FIELD]


def _fields(kv):
    """The (name, value) pairs the contract allows, plus what it removed.

    Idempotent by design: the producer boundary and the renderer both call it,
    so numbers keep their type and an already-filtered dict passes unchanged.
    """
    out, dropped = [], 0
    for k, v in (kv or {}).items():
        if isinstance(v, bool):
            out.append((k, "true" if v else "false"))
            continue
        if isinstance(v, (int, float)):
            out.append((k, v))
            continue
        kind = _FIELDS.get(k)
        val = _sanitise(kind, v) if kind else None
        if val is None:
            dropped += 1
            continue
        out.append((k, val))
    if dropped:
        out.append(("redacted", str(dropped)))
    return out


_RID = contextvars.ContextVar("onesrm_rid", default="")


def request_rid():
    """Ephemeral per-request correlation id — replaces the account id.

    Every line the request produces carries it, so login → sync → push lines
    still join up for one incident, and nothing survives the request.
    """
    rid = secrets.token_hex(4)
    _RID.set(rid)
    return rid


def clear_rid():
    _RID.set("")


def _render(record):
    """The one operator line: message + allowlisted fields + correlation id."""
    pairs = _fields(getattr(record, "kv", None))
    rid = _RID.get()
    if rid and all(k != "rid" for k, _ in pairs):
        pairs.append(("rid", rid))
    msg = _scrub(_redact_text(record.getMessage()))
    return " ".join([msg] + [f"{k}={_scrub(str(v))}" for k, v in pairs])


MAX_FRAMES = 6
MAX_CHAIN = 4


def _safe_path(filename):
    """Repo-relative when it is ours, bare basename for stdlib/site-packages."""
    try:
        rel = os.path.relpath(filename, os.getcwd())
    except ValueError:                       # different drive / odd path
        return os.path.basename(filename)
    return os.path.basename(filename) if rel.startswith("..") else rel


def _bounded_traceback(exc_info):
    """Exception class chain + safe frame locations. No source, no locals, no
    exception text.

    Full tracebacks wrote whole frames into onesrm.log and the ntfy body; a
    local variable holding a password then leaked through the traceback even
    after every field was redacted. Exception text is the other leak (an
    upstream body, a SQL statement with values), so only the class survives.
    """
    try:
        _, value, tb = exc_info
        frames = []
        while tb is not None and len(frames) < MAX_FRAMES:
            code = tb.tb_frame.f_code
            frames.append(f"  {_safe_path(code.co_filename)}:{tb.tb_lineno} in {code.co_name}")
            tb = tb.tb_next
        chain, seen = [], set()
        cur = value
        while cur is not None and len(chain) < MAX_CHAIN and id(cur) not in seen:
            seen.add(id(cur))
            chain.append(type(cur).__name__)
            cur = cur.__cause__ or cur.__context__
        return "\n".join(["Traceback (bounded: class + locations, no source, no messages):"]
                         + frames + [" <- ".join(chain)])
    except Exception:                        # a broken exc_info must not raise
        return "Traceback (unrenderable)"


class _Formatter(logging.Formatter):
    """Compact: TIMESTAMP LEVEL name message key=value ..."""
    def format(self, record):
        ts = self.formatTime(record, "%Y-%m-%dT%H:%M:%S")
        out = f"{ts} {record.levelname} {record.name} {_render(record)}"
        if record.exc_info:
            out += "\n" + _bounded_traceback(record.exc_info)   # never swallow tracebacks
        return out


class NtfyHandler(logging.Handler):
    """POST real faults to an ntfy topic (env NTFY_ALERT_URL): ERROR+ records
    or any record whose kv carries status>=500. Routine 4xx (typo'd password,
    bot 404, portal-busy 429) stays file-only — a tripwire that pages on typos
    trains the operator to ignore it. Rate-limited to 1/min — a failure storm
    must not become a notification storm; ponytail: drops the rest of the storm.
    ponytail: best-effort by design — emit() must never raise or log
    (logging a logging failure recurses)."""
    _MIN_INTERVAL = 60.0

    def __init__(self, url):
        super().__init__(level=logging.WARNING)
        self.url = url
        # time.monotonic() counts from HOST BOOT, so 0.0 here would swallow the
        # first alert on any host younger than _MIN_INTERVAL (fresh CI runner
        # VMs boot < 60s before tests run — test_logging_telemetry failed on
        # exactly that). Arm with the current clock instead: the first alert
        # is always sent.
        self._last = time.monotonic() - self._MIN_INTERVAL

    def emit(self, record):
        try:
            st = int(getattr(record, "kv", {}).get("status", 0))
        except (TypeError, ValueError):
            st = 0
        if record.levelno < logging.ERROR and st < 500:
            return
        now = time.monotonic()
        if now - self._last < self._MIN_INTERVAL:
            return
        self._last = now
        try:
            # same _render as stderr and the file: redaction cannot drift
            # between the three sinks, and an alert carries the full cause
            msg = f"OneSRM {record.levelname} {record.name}: {_render(record)}"[:MAX_ALERT]
            req = urllib.request.Request(self.url, data=msg.encode("utf-8"), method="POST")
        except Exception:
            return
        # POST off the logging hot path: Handler.handle() holds self.lock for
        # the whole emit, so a synchronous 5s urlopen (ntfy outage) stalled
        # request threads — gunicorn runs 8 threads sharing this lock.
        # A failed send re-arms the window in 10s instead of eating the next
        # 60s of alerts, and the 10s floor still bounds a dead-ntfy storm.
        def _send():
            try:
                urllib.request.urlopen(req, timeout=2).close()
            except Exception:
                self._last = time.monotonic() - self._MIN_INTERVAL + 10.0
        threading.Thread(target=_send, daemon=True).start()


def setup_logging():
    # audit 2026-10-07: levelling the ROOT at DEBUG opened every library's
    # debug channel (PIL/urllib3/asyncio: 346 junk lines in 15 prod days).
    # Root stays at INFO; only the onesrm.* tree obeys LOG_LEVEL.
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    logging.getLogger("onesrm").setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
    # onesrm.portal stays DEBUG even at prod INFO: the incident recipes
    # (invalid_captcha, step=post, silent_rejection, preflight detail) read
    # this namespace — its volume is ~190 lines/day, keep the forensics.
    logging.getLogger("onesrm.portal").setLevel(logging.DEBUG)
    root.handlers.clear()
    fmt = _Formatter()
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        # audit 2026-10-07: plain FileHandler grew unbounded (7.2MB in 15 days,
        # 95% of the data volume that also holds srm.db). Daily rotation,
        # 14 days kept = the forensic window prod investigations actually use.
        from logging.handlers import TimedRotatingFileHandler
        fh = TimedRotatingFileHandler(LOG_FILE, when="midnight", backupCount=14,
                                      encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError as e:
        # audit 2026-10-07: a missing/unwritable log file was itself silent —
        # prime suspect for "errors sometimes logged, sometimes missed"
        logging.getLogger("onesrm").warning("log file unavailable: %r", e)
    alert_url = os.environ.get("NTFY_ALERT_URL", "").strip()
    if alert_url:
        logging.getLogger("onesrm").addHandler(NtfyHandler(alert_url))
    logging.getLogger("onesrm").info("logging.level=%s initialized", LOG_LEVEL)


def log_with_kv(logger: logging.Logger, level: int, msg: str, **kv):
    if not logger.isEnabledFor(level):
        # Logger.handle() (unlike debug()/info()/warning()) BYPASSES the
        # logger's own level check — without this gate every kv record
        # ignores LOG_LEVEL: the healthcheck's "DEBUG" demoted lines still
        # wrote at prod INFO (the 86% noise cut never took effect).
        return
    record = logger.makeRecord(logger.name, level, "(setup)", 0, msg, (), None)
    # filter at the producer boundary too: whatever else reads record.kv (a
    # capture handler in tests, the ntfy pager) sees only contract fields, and
    # the correlation id is frozen on the record (a deferred formatter would
    # otherwise read it after the request cleared the contextvar)
    pairs = _fields(kv)
    rid = _RID.get()
    if rid and all(k != "rid" for k, _ in pairs):
        pairs.append(("rid", rid))
    record.kv = dict(pairs)
    logger.handle(record)
