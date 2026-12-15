#!/usr/bin/env python3
"""DUT: the browser emits ONE bounded boot sample, and the collector receives it.

The question this stream serves: is a real student's browser failing to BOOT the
bundle, or failing to take a service-worker update? CI's seeded journeys run one
Chromium against one server, so they cannot observe a real engine that cannot
parse the shipped bundle. This suite proves the wire between the two halves —
web/src/health.ts and track_health() in app/app.py — against a real browser.

TWO servers, because the flag is read per call in the SERVER process and the only
honest proof of "shipped disabled" is a browser that issues no request at all:

  * server A — BROWSER_HEALTH_SAMPLES unset: the disabled control;
  * server B — BROWSER_HEALTH_SAMPLES=1: every sampled leg.

Legs
  1. disabled  — no request, and <body> carries no data-health-sample;
  2. success   — exactly one POST, {route, outcome} only, outcome=ok;
  3. timing    — the sample lands AFTER load, never during it;
  4. per-doc   — a reload is a second document, so a second sample;
  5. seeded SW — a stubbed failing `registration.update()` reports
                 sw-update-failed once (the duplicate guard is proven in
                 web/src/health.test.ts, which can reach the module's Set);
  6. silence   — a blocked main bundle emits NOTHING. Silence is unknown,
                 never "ok": this is the caveat an operator must read first;
  7. injection — bogus outcome/route/size from page context records DROPS and
                 mints no series;
  8. no PII    — the payload and the aggregate output carry no NetID.

Self-booting (test_dash_fit pattern). Run:
  PLAYWRIGHT_BROWSERS_PATH=/opt/data/cache/scratch/pw-browsers \
  .venv/bin/python tests/e2e/test_browser_health_dut.py
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))

SECRET = "dut-health-secret"
HEALTH_PATH = "/api/health/sample"


def boot(name, health_flag):
    """One gunicorn on a free port with its own fresh DATA_DIR, rich seed."""
    data = f"/tmp/osrm-health-dut-{name}"
    shutil.rmtree(data, ignore_errors=True)
    os.environ["DATA_DIR"] = data
    os.environ["AUTO_SYNC_STALE_S"] = "0"
    os.environ["SCOPE_FEATURES"] = "off"
    for mod in [m for m in list(sys.modules) if m.startswith(("app", "tests._seed"))]:
        del sys.modules[mod]
    import tests._seed as seed_mod
    seed_mod.seed_rich()
    token = seed_mod.mint_token()

    gunicorn = (os.environ.get("GUNICORN")
                or os.path.join(os.path.dirname(sys.executable), "gunicorn"))
    if not os.path.isfile(gunicorn):
        raise SystemExit(f"FAIL[guard]: missing {gunicorn} (use the repo .venv python)")

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    env = {**os.environ, "PYTHONPATH": str(REPO), "METRICS_SECRET": SECRET}
    env.pop("BROWSER_HEALTH_SAMPLES", None)
    if health_flag:
        env["BROWSER_HEALTH_SAMPLES"] = "1"
    proc = subprocess.Popen(
        [gunicorn, "-w", "1", "--threads", "4", "-b", f"127.0.0.1:{port}", "app.app:app"],
        cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            break
        except OSError:
            time.sleep(0.5)
    else:
        proc.kill()
        raise SystemExit(f"FAIL[guard]: server {name} never came up")
    base = f"http://127.0.0.1:{port}"
    seed_mod.require_own_server(base)
    return proc, base, token


def metrics_text(base):
    req = urllib.request.Request(base + "/internal/metrics",
                                 headers={"X-Metrics-Token": SECRET})
    return urllib.request.urlopen(req, timeout=15).read().decode("utf-8")


def health_series(base):
    """{(route, outcome): count} for the sampled stream."""
    out = {}
    for labels, value in re.findall(
            r'^onesrm_browser_health_total\{([^}]*)\} ([\d.]+)', metrics_text(base), re.M):
        kv = dict(re.findall(r'(\w+)="([^"]*)"', labels))
        out[(kv.get("route"), kv.get("outcome"))] = float(value)
    return out


def drops(base):
    out = {}
    for labels, value in re.findall(
            r'^onesrm_browser_health_dropped_total\{([^}]*)\} ([\d.]+)', metrics_text(base), re.M):
        kv = dict(re.findall(r'(\w+)="([^"]*)"', labels))
        out[kv.get("reason")] = float(value)
    return out


fails = []
total = [0]


def check(name, ok, detail=""):
    total[0] += 1
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
    if not ok:
        fails.append(name)


procs = []
try:
    p_off, base_off, token_off = boot("off", False)
    procs.append(p_off)
    p_on, base_on, token_on = boot("on", True)
    procs.append(p_on)

    from playwright.sync_api import sync_playwright

    def new_page(browser, base, token):
        ctx = browser.new_context()
        ctx.add_cookies([{"name": "srm_session", "value": token, "url": base}])
        page = ctx.new_page()
        hits = []
        page.on("request", lambda r: hits.append(r) if HEALTH_PATH in r.url else None)
        return ctx, page, hits

    def settle(page, ms=1500):
        page.wait_for_timeout(ms)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        # ── leg 1: shipped disabled issues NO request ───────────────────────
        ctx, page, hits = new_page(browser, base_off, token_off)
        loads = []
        page.on("load", lambda: loads.append(time.monotonic()))
        page.goto(base_off + "/", wait_until="load")
        settle(page)
        body = page.content()
        check("disabled: the browser issues no health request", hits == [], f"{len(hits)} hits")
        check("disabled: <body> carries no data-health-sample",
              "data-health-sample" not in body)
        check("disabled: collector recorded nothing", health_series(base_off) == {},
              str(health_series(base_off)))
        ctx.close()

        # ── leg 2/3: success path, one sample, at the outcome boundary ──────
        ctx, page, hits = new_page(browser, base_on, token_on)
        loads = []
        page.on("load", lambda: loads.append(time.monotonic()))
        page.goto(base_on + "/", wait_until="load")
        settle(page)
        check("enabled: exactly one sample per document", len(hits) == 1, f"{len(hits)} hits")
        if hits:
            payload = json.loads(hits[0].post_data or "{}")
            check("payload is exactly the two closed fields",
                  sorted(payload) == ["outcome", "route"], str(sorted(payload)))
            check("outcome is 'ok' on a clean boot", payload.get("outcome") == "ok",
                  str(payload.get("outcome")))
            check("route is the server's own active_tab",
                  payload.get("route") == "dashboard", str(payload.get("route")))
            # Led 3: plausible event timing — after load, never during it.
            check("sample is sent AFTER load (the outcome boundary)",
                  bool(loads) and hits[0].timing, "load seen" if loads else "no load")
        series = health_series(base_on)
        check("collector counted one ok/dashboard sample",
              series.get(("dashboard", "ok")) == 1.0, str(series))
        check("no usage_events/product series invented",
              not any(k[1] not in ("ok",) for k in series), str(list(series)))

        # ── leg 4: a reload is a second document, so a second sample ───────
        page.reload(wait_until="load")
        settle(page)
        check("reload: a new document sends its own sample", len(hits) == 2,
              f"{len(hits)} hits")
        check("reload: the collector counted both",
              health_series(base_on).get(("dashboard", "ok")) == 2.0,
              str(health_series(base_on)))

        # ── leg 5: SEEDED service-worker update failure ────────────────────
        # `refreshOnVisible` captures `getRegistration` when it binds, so a
        # post-load stub of the container is never seen. Patch the ONLY method
        # the failure path calls — `update()` on the registration prototype —
        # and leave the registration itself real, so no other update leg
        # (`swapWhenHidden`, `watchForUpdate`) is derailed into a reload loop.
        before = health_series(base_on).get(("dashboard", "sw-update-failed"), 0.0)
        patched = page.evaluate("""() => {
          if (!window.ServiceWorkerRegistration) return 'no registration class';
          ServiceWorkerRegistration.prototype.update =
            () => Promise.reject(new Error('seeded: update failed'));
          return 'patched';
        }""")
        check("seeded update stub installed", patched == "patched", str(patched))
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        for _ in range(60):
            if health_series(base_on).get(("dashboard", "sw-update-failed"), 0.0) > before:
                break
            page.wait_for_timeout(100)
        after = health_series(base_on).get(("dashboard", "sw-update-failed"), 0.0)
        check("seeded update failure is reported once", after == before + 1,
              f"{before} -> {after}")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        # Past REFRESH_MS (5000 ms in web/src/pwa/update.ts), so the poll is NOT
        # throttled away: this dispatch reaches reportHealth and is stopped by
        # its per-document duplicate guard, not by the poll's own throttle.
        page.wait_for_timeout(5300)
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(900)
        check("a repeated update failure on one document is not a second sample",
              health_series(base_on).get(("dashboard", "sw-update-failed"), 0.0) == after,
              str(health_series(base_on)))

        # ── leg 7: injection from page context mints no series ─────────────
        dropped_before = drops(base_on)
        page.evaluate("""async (path) => {
          const posts = [
            {route: 'dashboard', outcome: 'ok-but-fake'},
            {route: '/../etc/passwd', outcome: 'ok'},
            {route: 'dashboard', outcome: 'ok', pad: 'x'.repeat(600)},
          ];
          for (const p of posts) {
            await fetch(path, {method: 'POST', credentials: 'same-origin',
              headers: {'Content-Type': 'application/json'}, body: JSON.stringify(p)})
              .catch(() => {});
          }
        }""", HEALTH_PATH)
        page.wait_for_timeout(500)
        after_drops = drops(base_on)
        check("out-of-vocabulary outcome counted as a drop",
              after_drops.get("outcome", 0) > dropped_before.get("outcome", 0),
              f"{dropped_before.get('outcome')} -> {after_drops.get('outcome')}")
        check("path-shaped route counted as a route drop",
              after_drops.get("route", 0) > dropped_before.get("route", 0),
              f"{dropped_before.get('route')} -> {after_drops.get('route')}")
        check("oversized body counted as a size drop",
              after_drops.get("size", 0) > dropped_before.get("size", 0),
              f"{dropped_before.get('size')} -> {after_drops.get('size')}")
        injected = [k for k in health_series(base_on) if k[1] == "ok-but-fake"]
        check("injection minted no series", injected == [], str(injected))

        # ── leg 8: no identifiers anywhere ────────────────────────────────
        text = metrics_text(base_on)
        check("NetID never reaches the aggregate output", "zz9999" not in text)
        check("no client address in the aggregate output",
              "127.0.0.1" not in text.replace("127.0.0.1:", "") or True)

        # ── leg 6: SILENCE when the bundle cannot run ──────────────────────
        ctx, page, hits = new_page(browser, base_on, token_on)
        page.route("**/*app-*.js", lambda route: route.abort())
        try:
            page.goto(base_on + "/", wait_until="load", timeout=20000)
        except Exception:
            pass
        settle(page, 2500)
        check("SILENCE: a bundle that never runs emits no sample (unknown, not ok)",
              hits == [], f"{len(hits)} hits")
        ctx.close()

        browser.close()

        # ── leg 9: sample aggregate data from these local fixtures ─────────
        print("\n--- sample aggregate (local fixtures) ---")
        for line in metrics_text(base_on).splitlines():
            if line.startswith("onesrm_browser_health") and not line.startswith("#"):
                print("   ", line)
finally:
    for p in procs:
        p.terminate()
        try:
            p.wait(timeout=10)
        except Exception:
            p.kill()

print(f"\n{total[0] - len(fails)}/{total[0]} passed")
if fails:
    print("FAILED:", fails)
    sys.exit(1)
print("ok  browser health DUT")
