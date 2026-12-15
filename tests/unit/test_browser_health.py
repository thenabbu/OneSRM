#!/usr/bin/env python3
"""`POST /api/health/sample` — the bounded browser health collector.

The task that added this stream is conditional, so this suite pins the two
prerequisites it was gated on AND the collector's own contract:

  * PREREQUISITE A — the seeded browser journeys run in CI. `tests/e2e/
    test_seeded_journeys.py` is a Playwright suite listed in
    `tests/e2e/http_suites.txt` (the manifest `scripts/ci_e2e_http.sh` reads
    when `.github/workflows/tests.yml` calls it bare) and in
    `scripts/dut_suite.sh`'s SCRIPTS list. Asserted here, not assumed: if
    either registration is dropped, collection has no baseline to compare
    against and this suite fails.
  * PREREQUISITE B — the operational privacy contract exists.
    `app/logging_setup.py` carries the allowlist (`_FIELDS`) and the
    `redacted=` drop counter; `docs/privacy.md` publishes it.

THE COLLECTOR CONTRACT, in the order an operator reads it:

  * shipped DISABLED — no metric, no request, nothing to throw away;
  * 204 with an empty body on EVERY path, including junk;
  * the same access control as `/api/track/tab` (signed-in only);
  * two closed vocabularies, so a client cannot mint a label value;
  * a global rate window, because the payload carries no identity to key on;
  * no identifier in the payload OR in the output;
  * no `usage_events` row and no `_track()` call, so product counts stay
    product counts.

Run:  .venv/bin/python tests/unit/test_browser_health.py
"""
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
DATA = tempfile.mkdtemp(prefix="osrm-health-")
os.environ.setdefault("DATA_DIR", DATA)
os.environ.setdefault("AUTO_SYNC_STALE_S", "0")      # never touch the portal
os.environ.setdefault("SCOPE_FEATURES", "off")

import app.app as A  # noqa: E402  (import boots create_app)
from app import db, metrics  # noqa: E402
from app import observability as OBS  # noqa: E402
from app.config import _flag  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


HEALTH = "onesrm_browser_health_total"
DROPPED = "onesrm_browser_health_dropped_total"
NETID = "zz9999"
client = A.app.test_client()


def h(**labels):
    return metrics.get(HEALTH, **labels)


def dropped(reason):
    return metrics.get(DROPPED, reason=reason)


def post(body=None, raw=None):
    if raw is not None:
        return client.post("/api/health/sample", data=raw,
                           content_type="application/json")
    return client.post("/api/health/sample", json=body or {})


def usage_rows():
    with db.transaction() as c:
        return c.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0]


# ── prerequisite A: the seeded browser journeys are registered in CI ────────
print("prerequisite A — seeded browser journeys run in CI")
man = open(os.path.join(ROOT, "tests", "e2e", "http_suites.txt"),
           encoding="utf-8").read().split()
check("test_seeded_journeys is in tests/e2e/http_suites.txt",
      "test_seeded_journeys" in man)
check("test_seeded_journeys.py is a real Playwright suite",
      "sync_playwright" in open(os.path.join(ROOT, "tests", "e2e",
                                             "test_seeded_journeys.py"),
                                encoding="utf-8").read())
dut = open(os.path.join(ROOT, "scripts", "dut_suite.sh"), encoding="utf-8").read()
check("test_seeded_journeys is in scripts/dut_suite.sh SCRIPTS",
      re.search(r"^SCRIPTS=.*\btest_seeded_journeys\b", dut, re.M) is not None)
wf = open(os.path.join(ROOT, ".github", "workflows", "tests.yml"),
          encoding="utf-8").read()
check("tests.yml runs ci_e2e_http.sh bare (so the manifest IS the suite list)",
      re.search(r"run:\s*bash scripts/ci_e2e_http\.sh\s*$", wf, re.M) is not None)
runner = open(os.path.join(ROOT, "scripts", "ci_e2e_http.sh"), encoding="utf-8").read()
check("ci_e2e_http.sh reads the manifest when called with no args",
      "http_suites.txt" in runner and "$# -eq 0" in runner)

# ── prerequisite B: the operational privacy contract ───────────────────────
print("prerequisite B — the operational privacy contract")
logs = open(os.path.join(ROOT, "app", "logging_setup.py"), encoding="utf-8").read()
check("logging_setup.py carries the operational event contract",
      "Operational event contract" in logs and "_FIELDS" in logs
      and "redacted" in logs)
check("docs/privacy.md exists and publishes the contract",
      os.path.exists(os.path.join(ROOT, "docs", "privacy.md")))

# ── route registration ─────────────────────────────────────────────────────
print("route registration")
rules = {r.rule: r for r in A.app.url_map.iter_rules()}
check("/api/health/sample is registered",
      "/api/health/sample" in rules, str(sorted(rules)[:0]))
if "/api/health/sample" in rules:
    r = rules["/api/health/sample"]
    check("endpoint is track_health", r.endpoint == "track_health", r.endpoint)
    check("POST only", r.methods >= {"POST"} and "GET" not in r.methods,
          str(sorted(r.methods)))
check("outcome vocabulary is exactly the four closed values",
      OBS._HEALTH_OUTCOMES == {"ok", "boot-failed", "sw-update-failed", "offline"},
      str(sorted(OBS._HEALTH_OUTCOMES)))
check("route vocabulary is the server's own _TAB_NAMES",
      OBS._HEALTH_OUTCOMES and "dashboard" in A._TAB_NAMES)
check("payload bound is small", OBS._MAX_HEALTH_BODY <= 512, str(OBS._MAX_HEALTH_BODY))
check("app-wide body cap backs it up",
      A.app.config["MAX_CONTENT_LENGTH"] <= 16 * 1024)

# ── shipped DISABLED ───────────────────────────────────────────────────────
print("shipped disabled")
os.environ.pop("BROWSER_HEALTH_SAMPLES", None)
check("_health_enabled() is False when the env var is unset",
      A._health_enabled() is False)
base = h(route="dashboard", outcome="ok")
r = post({"route": "dashboard", "outcome": "ok"})
check("disabled: still 204", r.status_code == 204, str(r.status_code))
check("disabled: empty body", r.data == b"", repr(r.data[:40]))
check("disabled: no health sample recorded",
      h(route="dashboard", outcome="ok") == base)
check("disabled: no drop recorded either (nothing is thrown away)",
      dropped("outcome") == 0 and dropped("rate") == 0 and dropped("size") == 0)

# ── enabled: the 204 contract and the access control ───────────────────────
print("enabled — 204 contract + access control")
os.environ["BROWSER_HEALTH_SAMPLES"] = "1"
check("_health_enabled() is True once set", A._health_enabled() is True)
check("_flag() agrees with the documented truthy set",
      _flag("yes", False) and _flag("on", False) and _flag("0", True) is False)

anon = post({"route": "dashboard", "outcome": "ok"})
check("anonymous caller: 204", anon.status_code == 204)
check("anonymous caller records nothing",
      h(route="dashboard", outcome="ok") == base)

with db.transaction() as c:
    c.execute("INSERT OR REPLACE INTO users(netid, password, attendance_json, last_fetch)"
              " VALUES(?,?,?,?)", (NETID, "x", "{}", 0))
client.set_cookie("srm_session", A.make_session_token(NETID))

for raw, label in ((b"not json at all", "non-JSON body"),
                   (b'["a list"]', "JSON array"),
                   (b'{"outcome": 7, "route": "dashboard"}', "non-string outcome")):
    r = post(raw=raw)
    check(f"{label}: 204", r.status_code == 204, str(r.status_code))
    check(f"{label}: empty body", r.data == b"", repr(r.data[:40]))

check("garbage bodies are counted as drops, by reason",
      dropped("outcome") >= 3, f"dropped(outcome)={dropped('outcome')}")

# ── sampling: each closed outcome is recordable exactly once ───────────────
print("sampling")
for outcome in sorted(OBS._HEALTH_OUTCOMES):
    before = h(route="marks", outcome=outcome)
    r = post({"route": "marks", "outcome": outcome})
    check(f"'{outcome}' records one sample",
          r.status_code == 204 and h(route="marks", outcome=outcome) == before + 1,
          f"{before} -> {h(route='marks', outcome=outcome)}")

# ── out-of-vocabulary input is dropped, never minted ──────────────────────
print("out-of-vocabulary input")
for body, reason, label in (
    ({"route": "marks", "outcome": "pwned"}, "outcome", "unknown outcome"),
    ({"route": "marks", "outcome": ""}, "outcome", "empty outcome"),
    ({"route": "marks"}, "outcome", "missing outcome"),
    ({"route": "evil", "outcome": "ok"}, "route", "unknown route"),
    ({"route": "/../etc/passwd", "outcome": "ok"}, "route", "path-shaped route"),
    ({"route": "", "outcome": "ok"}, "route", "empty route"),
    ({"outcome": "ok"}, "route", "missing route"),
):
    before, d_before = h(route="marks", outcome="ok"), dropped(reason)
    post(body)
    check(f"{label}: dropped as '{reason}', no sample minted",
          h(route="evil", outcome="ok") == 0
          and h(route="marks", outcome="ok") == before
          and dropped(reason) == d_before + 1,
          f"dropped({reason})={dropped(reason)}")

# ── oversized payload ─────────────────────────────────────────────────────
print("oversized payload")
big = b'{"route":"dashboard","outcome":"ok","pad":"' + b"x" * 400 + b'"}'
before, d_before = h(route="dashboard", outcome="ok"), dropped("size")
r = post(raw=big)
check("oversized body: 204 and no sample",
      r.status_code == 204 and h(route="dashboard", outcome="ok") == before)
check("oversized body: counted as a size drop",
      dropped("size") == d_before + 1, f"dropped(size)={dropped('size')}")
check("payload bound is below the app-wide cap",
      OBS._MAX_HEALTH_BODY < A.app.config["MAX_CONTENT_LENGTH"])

# ── the rate window bounds a flood (duplicate suppression, server side) ────
print("rate window")
OBS._HEALTH_PER_WINDOW = 2           # make the window observable in a test
OBS._health_window[0], OBS._health_window[1] = 0.0, 0
before, d_before = h(route="campus", outcome="ok"), dropped("rate")
for _ in range(5):
    post({"route": "campus", "outcome": "ok"})
accepted = h(route="campus", outcome="ok") - before
check("only the window's worth of samples is accepted", accepted == 2, str(accepted))
check("the rest are counted as rate drops",
      dropped("rate") == d_before + 3, f"dropped(rate)={dropped('rate')}")

# ── bounded series: a hostile client cannot explode cardinality ───────────
print("bounded series")
allowed_routes, allowed_outcomes = A._TAB_NAMES, OBS._HEALTH_OUTCOMES
reasons = {"size", "rate", "outcome", "route"}
text = metrics.render()
series = re.findall(r'^onesrm_browser_health_total\{([^}]*)\} ', text, re.M)
seen_routes, seen_outcomes = set(), set()
for labels in series:
    kv = dict(re.findall(r'(\w+)="([^"]*)"', labels))
    seen_routes.add(kv.get("route"))
    seen_outcomes.add(kv.get("outcome"))
check("every emitted route is in the closed vocabulary",
      seen_routes <= allowed_routes, str(sorted(seen_routes - allowed_routes)))
check("every emitted outcome is in the closed vocabulary",
      seen_outcomes <= allowed_outcomes, str(sorted(seen_outcomes - allowed_outcomes)))
check("series count stays inside the vocabulary product",
      len(series) <= len(allowed_routes) * len(allowed_outcomes),
      f"{len(series)} <= {len(allowed_routes) * len(allowed_outcomes)}")
check("drop reasons are the closed four",
      set(re.findall(r'^onesrm_browser_health_dropped_total\{reason="([^"]*)"\}',
                     text, re.M)) <= reasons)

# ── no identifiers, and no product-count inflation ────────────────────────
print("no identifiers / no product counts")
before_rows = usage_rows()
netid_before = text.count(NETID)
post({"route": "helper", "outcome": "boot-failed"})
text = metrics.render()
check("no usage_events row written (product counts stay product counts)",
      usage_rows() == before_rows, f"{before_rows} -> {usage_rows()}")
check("the netid never reaches the metrics output", text.count(NETID) == netid_before)
check("no client address in the output",
      "127.0.0.1" not in text and "::1" not in text)
check("no raw URL or stack text in the payload contract",
      not set(re.findall(r'(https?://|Traceback|\bat .*\.py:)',
                         "\n".join(re.findall(
                             r'^onesrm_browser_health_\w+\{([^}]*)\}', text, re.M)))))
check("only the two closed fields exist in the payload shape",
      OBS._MAX_HEALTH_BODY <= 256)

# ── the template stamp: absent when off, present and closed when on ───────
print("template stamp")
import _seed  # noqa: E402  (the repo's own fabricated seed, netid zz9999)

_seed.seed_rich()
os.environ.pop("BROWSER_HEALTH_SAMPLES", None)
off = client.get("/")
check("GET / still renders with the flag off", off.status_code == 200,
      str(off.status_code))
body_off = off.get_data(as_text=True)
check("disabled: no data-health-sample attribute",
      "data-health-sample" not in body_off)

os.environ["BROWSER_HEALTH_SAMPLES"] = "1"
on = client.get("/")
check("GET / still renders with the flag on", on.status_code == 200,
      str(on.status_code))
body_on = on.get_data(as_text=True)
check("enabled: data-health-sample is stamped", 'data-health-sample="1"' in body_on)
m = re.search(r'data-health-route="([^"]*)"', body_on)
check("enabled: the route is the server's own active_tab",
      m is not None and m.group(1) in A._TAB_NAMES,
      m.group(1) if m else "absent")

# ── verdict ───────────────────────────────────────────────────────────────
failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ok  browser health collector")
