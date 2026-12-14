"""Tick endpoint spec: auth (bare 401), dry-run never claims, allowlist
hold, deadline cut-off + next-tick catch-up, idempotency, concurrent ticks."""
import json, os, sys, tempfile, threading, time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="osrm-push-tick-")
os.environ["PUSH_TICK_SECRET"] = "s3kr3t-tick"

import app.app as A
from app import metrics as M
from app import observability as OBS
from app import push_store as S
from app.push_calc import IST

fails = []
def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
    if not ok:
        fails.append(name)

# ── seed: user + Monday 09:30 class + one subscription ────────────────
PERSONAL = {"Program": "Computer Science and Engineering Cloud Computing [B.Tech]",
            "Batch": "2025", "Semester": "III SEMESTER", "Section": "A"}
c = A.db()
c.execute("INSERT OR REPLACE INTO users(netid, password, personal_details_json, last_fetch) "
          "VALUES('zz9999', 'unused', ?, 0)", (json.dumps(PERSONAL),))
gk = A._group_key(PERSONAL)
c.execute("INSERT OR IGNORE INTO timetable_groups(group_key,program,batch,semester,section) "
          "VALUES(?, 'CSE CC', 2025, 3, 'A')", (gk,))
gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
c.execute("INSERT INTO timetable_slots(group_id,day,period,subject_code,subject_name,location) "
          "VALUES(?, 'Monday', 1, '21CSC202J', 'Operating Systems', 'Lab C-6/7')", (gid,))
c.commit(); c.close()
sub = S.upsert_subscription("zz9999", "https://fcm.googleapis.com/push/abc", "pk", "au", "Chrome")

NOW = datetime(2026, 10, 5, 9, 25, tzinfo=IST)      # Monday, 5 min before P1
CONF_LIVE = {"enabled": True, "dry_run": False, "allow": set(), "tick_secret": "s3kr3t-tick",
             "private": "PRIV", "public": "PUB", "subject": "mailto:a@b.c", "configured": True}
sent_jobs = []
def fake_batch(jobs, deadline):
    for j in jobs:
        j["outcome"] = {"ok": True, "http_status": 201, "dead": False, "retryable": False}
    sent_jobs.extend(jobs)
    return jobs

def reset_log():
    c = A.db(); c.execute("DELETE FROM push_sent_log"); c.commit(); c.close()

# ── HTTP auth ─────────────────────────────────────────────────────────
cl = A.app.test_client()
r = cl.post("/internal/push/tick")
check("no secret header -> bare 401", r.status_code == 401 and r.data == b"", f"{r.status_code} {r.data!r}")
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "wrong"})
check("wrong secret -> bare 401", r.status_code == 401 and r.data == b"", f"{r.status_code} {r.data!r}")
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
check("right secret -> 200 JSON summary", r.status_code == 200 and r.get_json().get("ok") is True
      and r.get_json().get("mode") in ("off", "dry-run", "live"), str(r.get_json()))
saved = os.environ.pop("PUSH_TICK_SECRET")
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
check("secret unset -> 401 (feature stays off)", r.status_code == 401, str(r.status_code))
os.environ["PUSH_TICK_SECRET"] = saved

# ── dry-run: computes, logs, NEVER claims ─────────────────────────────
reset_log()
res = A._run_tick(now=NOW, conf=dict(CONF_LIVE, enabled=False), send_batch=fake_batch)
check("off mode: due computed", res["mode"] == "off" and res["due"] == 1 and res["audited"] == 1, str(res))
check("off mode: nothing claimed, nothing sent", res["claimed"] == 0 and len(sent_jobs) == 0
      and S.sent_state_for("2026-10-05") == {}, str(res))
res = A._run_tick(now=NOW, conf=dict(CONF_LIVE, dry_run=True), send_batch=fake_batch)
check("dry-run mode: same, still unclaimed", res["mode"] == "dry-run" and res["due"] == 1
      and res["claimed"] == 0 and len(sent_jobs) == 0, str(res))

# ── per-type pref: notify_reminders=0 drops the account before due-calc ──
S.set_settings("zz9999", notify_reminders=False)
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
check("muted reminders: account excluded (0 due/claimed)",
      res["due"] == 0 and res["claimed"] == 0 and len(sent_jobs) == 0
      and S.sent_state_for("2026-10-05") == {}, str(res))
S.set_settings("zz9999", notify_reminders=True)
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
check("unmuted: due returns", res["due"] == 1, str(res))
reset_log(); sent_jobs.clear()

# ── live: claim + send + record, then idempotent ──────────────────────
reset_log(); sent_jobs.clear()
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
check("live: due/claimed/sent", res["due"] == 1 and res["claimed"] == 1 and res["sent"] == 1, str(res))
st = S.sent_state_for("2026-10-05")
check("sent row recorded with 201", list(st.values())[0][0] == "sent", str(st))
check("payload has real countdown + room",
      "in 5 min" in sent_jobs[0]["payload"]["body"] and sent_jobs[0]["payload"]["body"].endswith(" · Lab C-6/7"),
      str(sent_jobs[0]["payload"]))
check("ttl is real seconds to start", sent_jobs[0]["ttl"] == 300, str(sent_jobs[0]["ttl"]))
res2 = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
check("second tick: idempotent (0 due, 0 sent)", res2["due"] == 0 and res2["claimed"] == 0 and res2["sent"] == 0, str(res2))

# ── allowlist: held without claiming, sends once allowed ──────────────
reset_log(); sent_jobs.clear()
res = A._run_tick(now=NOW, conf=dict(CONF_LIVE, allow={"zz9990"}), send_batch=fake_batch)
check("not allowlisted -> held, unclaimed", res["held"] == 1 and res["claimed"] == 0 and not sent_jobs
      and S.sent_state_for("2026-10-05") == {}, str(res))
res = A._run_tick(now=NOW, conf=dict(CONF_LIVE, allow={"zz9999"}), send_batch=fake_batch)
check("allowlisted -> sent (held tick did not consume it)", res["sent"] == 1 and len(sent_jobs) == 1, str(res))

# ── deadline: skip without claiming -> next tick catches up ───────────
reset_log(); sent_jobs.clear()
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch, deadline_s=-1)
check("deadline passed -> skipped, NOT claimed", res["skipped_deadline"] == 1 and res["claimed"] == 0
      and S.sent_state_for("2026-10-05") == {}, str(res))
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
check("next tick picks it up (catch-up window open)", res["sent"] == 1, str(res))

# ── concurrent ticks: exactly one send ────────────────────────────────
reset_log(); sent_jobs.clear()
gate = threading.Event()
def slow_batch(jobs, deadline):
    for j in jobs:
        j["outcome"] = {"ok": True, "http_status": 201, "dead": False, "retryable": False}
    sent_jobs.extend(jobs)
    gate.wait(5)          # hold tick A mid-send while tick B runs
    return jobs
out_a = {}
def tick_a(): out_a["res"] = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=slow_batch)
t = threading.Thread(target=tick_a); t.start()
for _ in range(100):      # wait until A has claimed (inside send_batch)
    if sent_jobs: break
    time.sleep(0.05)
out_b = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
gate.set(); t.join(5)
check("tick B sees the claim -> 0 due", out_b["due"] == 0 and out_b["claimed"] == 0, str(out_b))
check("exactly ONE push sent overall", len(sent_jobs) == 1, str(len(sent_jobs)))
check("tick A completed", out_a.get("res", {}).get("sent") == 1, str(out_a))

# ── dead-man metrics: onesrm_push_tick_total + last-success gauge ──────
# (the observability stack scrapes these; no PII may ever enter a label)
M.reset()
A._PUSH_TICK_LAST_OK["ts"] = 0.0

# a successful authenticated tick bumps outcome=ok and stamps the gauge
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
got_ok = M.get("onesrm_push_tick_total", outcome="ok")
check("tick ok -> onesrm_push_tick_total{outcome=ok} counted",
      r.status_code == 200 and got_ok == 1, f"{r.status_code} count={got_ok}")
check("tick ok -> last-success gauge stamped (>0)",
      A._PUSH_TICK_LAST_OK["ts"] > 0, str(A._PUSH_TICK_LAST_OK["ts"]))

# an unauthenticated (wrong secret) tick must NOT move the dead-man signal:
# an outside prober could otherwise fake scheduler liveness
before_ok, before_ts = got_ok, A._PUSH_TICK_LAST_OK["ts"]
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "wrong"})
check("wrong-secret tick leaves counter AND gauge untouched",
      r.status_code == 401
      and M.get("onesrm_push_tick_total", outcome="ok") == before_ok
      and A._PUSH_TICK_LAST_OK["ts"] == before_ts,
      f"{r.status_code} ok={M.get('onesrm_push_tick_total', outcome='ok')} ts={A._PUSH_TICK_LAST_OK['ts']}")

# a tick whose _run_tick raises counts outcome=error and does not stamp
real_run, A._PUSH_TICK_LAST_OK["ts"] = A._run_tick, 0.0
def _boom(**kw):
    raise RuntimeError("tick exploded")
A._run_tick = _boom
try:
    import werkzeug.serving  # noqa: F401
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
finally:
    A._run_tick = real_run
got_err = M.get("onesrm_push_tick_total", outcome="error")
check("raising tick -> outcome=error counted, gauge NOT stamped",
      r.status_code == 500 and got_err == 1 and A._PUSH_TICK_LAST_OK["ts"] == 0.0,
      f"{r.status_code} error={got_err} ts={A._PUSH_TICK_LAST_OK['ts']}")

# the gauge renders through /internal/metrics (what Prometheus scrapes)
os.environ["METRICS_SECRET"] = "s3kr3t-metrics"
try:
    M.reset()
    M.inc("onesrm_push_tick_total", outcome="ok")
    A._PUSH_TICK_LAST_OK["ts"] = 1792250000.0
    r = cl.get("/internal/metrics", headers={"X-Metrics-Token": "s3kr3t-metrics"})
    body = r.data.decode() if r.status_code == 200 else ""
    check("/internal/metrics exposes the tick counter + gauge",
          r.status_code == 200
          and 'onesrm_push_tick_total{outcome="ok"} 1' in body
          and "onesrm_push_tick_last_success_timestamp_seconds 1792250000.0" in body,
          f"{r.status_code} {body[:200]!r}")
    check("tick metrics carry no PII label (outcome only)",
          'onesrm_push_tick_total{' in body
          and "netid" not in body and "user=" not in body and "ip=" not in body,
          "body contains netid/user/ip")
finally:
    os.environ.pop("METRICS_SECRET", None)
    A._PUSH_TICK_LAST_OK["ts"] = 0.0

# ── pipeline signals: invocation, readiness, dispositions ─────────────
# Rendered through the SAME exposition /internal/metrics serves, so these are
# the operator's view, not a test-only accessor.
def series(name):
    out = {}
    for ln in M.render().splitlines():
        if ln.startswith("#") or not ln.startswith(name):
            continue
        if ln[len(name):][:1] not in (" ", "{"):
            continue                     # mode must not match mode_mismatch
        head, _, val = ln.rpartition(" ")
        out[head] = float(val)
    return out

def sval(name, **labels):
    lbl = ",".join(f'{k}="{v}"' for k, v in labels.items())
    return series(name).get(name + ("{" + lbl + "}" if lbl else ""))

def setenv(**kv):
    for k, v in kv.items():
        if v is None: os.environ.pop(k, None)
        else: os.environ[k] = v

# no intent declared -> no expected/mismatch series at all (never a fake 0)
setenv(PUSH_ENABLED=None, PUSH_DRY_RUN=None, PUSH_EXPECTED_MODE=None,
       VAPID_PRIVATE_KEY=None, VAPID_PUBLIC_KEY=None, VAPID_SUBJECT=None)
check("no PUSH_EXPECTED_MODE -> no expected/mismatch series",
      series("onesrm_push_expected_mode") == {} and series("onesrm_push_mode_mismatch") == {},
      str(series("onesrm_push_expected_mode")))
check("mode off series present, configured 0, ready 0",
      sval("onesrm_push_mode", mode="off") == 1.0
      and sval("onesrm_push_configured") == 0.0 and sval("onesrm_push_ready") == 0.0,
      str(series("onesrm_push_mode")))

# unconfigured live is "misconfigured": ready stays 0 even in live mode
setenv(PUSH_ENABLED="1", PUSH_DRY_RUN=None, PUSH_EXPECTED_MODE="live")
check("live without VAPID keys -> configured 0, ready 0, mismatch 0",
      sval("onesrm_push_configured") == 0.0 and sval("onesrm_push_ready") == 0.0
      and sval("onesrm_push_mode_mismatch") == 0.0 and sval("onesrm_push_mode", mode="live") == 1.0,
      str(series("onesrm_push_mode_mismatch")))

# dry run: mode says so, readiness stays 0 (nothing can be delivered)
setenv(PUSH_DRY_RUN="1", VAPID_PRIVATE_KEY="PRIV", VAPID_PUBLIC_KEY="PUB",
       VAPID_SUBJECT="mailto:a@b.c")
check("dry-run -> mode{dry-run}=1, ready 0",
      sval("onesrm_push_mode", mode="dry-run") == 1.0 and sval("onesrm_push_ready") == 0.0,
      str(series("onesrm_push_mode")))

# expected live + actually live + configured -> ready, no mismatch
setenv(PUSH_DRY_RUN=None)
check("expected live, actually live -> ready 1, mismatch 0",
      sval("onesrm_push_ready") == 1.0 and sval("onesrm_push_mode_mismatch") == 0.0,
      str(series("onesrm_push_ready")))

# expected live, actually off -> the mismatch signal
setenv(PUSH_ENABLED=None)
check("expected live, actually off -> mismatch 1, ready 0",
      sval("onesrm_push_mode_mismatch") == 1.0 and sval("onesrm_push_ready") == 0.0,
      str(series("onesrm_push_mode_mismatch")))

# the tick RESPONSE carries the same answer for the cron log (the route tick
# uses the REAL clock, so due is asserted on the seeded-clock snapshots below)
reset_log()
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
j = r.get_json()
check("tick response: mode off, expected live, ready false",
      r.status_code == 200 and j["mode"] == "off" and j["expected_mode"] == "live"
      and j["ready"] is False, str(j))
setenv(PUSH_EXPECTED_MODE=None)

# auth: a bad secret moves NOTHING; a good one stamps invocation (liveness),
# and only a COMPLETED tick stamps last-success
M.reset()
OBS._PUSH_TICK_LAST_INVOCATION["ts"] = 0.0
A._PUSH_TICK_LAST_OK["ts"] = 0.0
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "wrong"})
check("bad auth: no invocation stamp, no success stamp",
      r.status_code == 401 and OBS._PUSH_TICK_LAST_INVOCATION["ts"] == 0.0
      and A._PUSH_TICK_LAST_OK["ts"] == 0.0, str(OBS._PUSH_TICK_LAST_INVOCATION))
r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
check("authenticated tick: invocation AND success stamped",
      r.status_code == 200 and OBS._PUSH_TICK_LAST_INVOCATION["ts"] > 0
      and A._PUSH_TICK_LAST_OK["ts"] > 0, str(OBS._PUSH_TICK_LAST_INVOCATION))

# application failure AFTER authenticated invocation: the caller is proven
# alive while completion is not
run_before = A._run_tick
OBS._PUSH_TICK_LAST_INVOCATION["ts"] = 0.0
A._PUSH_TICK_LAST_OK["ts"] = 0.0
A._run_tick = lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
finally:
    A._run_tick = run_before
check("tick raises after auth: invocation stamped, success NOT stamped",
      r.status_code == 500 and OBS._PUSH_TICK_LAST_INVOCATION["ts"] > 0
      and A._PUSH_TICK_LAST_OK["ts"] == 0.0, f"{r.status_code} {OBS._PUSH_TICK_LAST_INVOCATION}")
OBS._PUSH_TICK_LAST_INVOCATION["ts"] = 0.0

# dispositions in the last-tick snapshot: each state, one tick
reset_log(); sent_jobs.clear()
A._run_tick(now=NOW, conf=dict(CONF_LIVE, enabled=False), send_batch=fake_batch)
check("off snapshot: due 1 / audited 1 / claimed 0",
      sval("onesrm_push_tick_items", state="due") == 1.0
      and sval("onesrm_push_tick_items", state="audited") == 1.0
      and sval("onesrm_push_tick_items", state="claimed") == 0.0,
      str(series("onesrm_push_tick_items")))
reset_log()
A._run_tick(now=NOW, conf=dict(CONF_LIVE, dry_run=True), send_batch=fake_batch)
check("dry-run snapshot: due 1 / audited 1 / claimed 0",
      sval("onesrm_push_tick_items", state="due") == 1.0
      and sval("onesrm_push_tick_items", state="audited") == 1.0
      and sval("onesrm_push_tick_items", state="claimed") == 0.0,
      str(series("onesrm_push_tick_items")))
reset_log()
res = A._run_tick(now=NOW, conf=dict(CONF_LIVE, configured=False), send_batch=fake_batch)
check("unconfigured live: response ready false, audited not claimed",
      res["ready"] is False and res["audited"] == 1 and res["claimed"] == 0, str(res))

reset_log(); sent_jobs.clear()
A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
res2 = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
check("ready but idle: second tick due 0, ready true",
      res2["ready"] is True and res2["due"] == 0
      and sval("onesrm_push_tick_items", state="due") == 0.0, str(res2))

reset_log(); sent_jobs.clear()
A._run_tick(now=NOW, conf=dict(CONF_LIVE, allow={"zz9990"}), send_batch=fake_batch)
check("held work visible in the snapshot",
      sval("onesrm_push_tick_items", state="held") == 1.0
      and sval("onesrm_push_tick_items", state="claimed") == 0.0,
      str(series("onesrm_push_tick_items")))

reset_log(); sent_jobs.clear()
A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch, deadline_s=-1)
check("deadline skipping visible in the snapshot",
      sval("onesrm_push_tick_items", state="skipped_deadline") == 1.0
      and sval("onesrm_push_tick_items", state="claimed") == 0.0,
      str(series("onesrm_push_tick_items")))

# one due batch counts ONCE: a retryable failure + its retry is one reminder
M.reset(); reset_log(); sent_jobs.clear()
def fail_batch(jobs, deadline):
    for j in jobs:
        j["outcome"] = {"ok": False, "http_status": 503, "dead": False, "retryable": True}
    sent_jobs.extend(jobs)
    return jobs
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fail_batch)
check("provider reject: failed 1, reminder claimed once",
      res["failed"] == 1 and res["claimed"] == 1
      and M.get("onesrm_push_reminders_claimed_total") == 1
      and sval("onesrm_push_tick_items", state="failed") == 1.0, str(res))
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
check("retried claim: sent 1, counter STILL 1 (no double count)",
      res["sent"] == 1 and res["claimed"] == 1
      and M.get("onesrm_push_reminders_claimed_total") == 1, str(res))

# an accepted send is provider acceptance, NOT device delivery: no receipt row
reset_log(); sent_jobs.clear()
real_webpush = A.push_send.webpush
class _Resp201:
    status_code = 201
A.push_send.webpush = lambda **kw: _Resp201()
try:
    res = A._run_tick(now=NOW, conf=CONF_LIVE)      # the REAL send_batch path
finally:
    A.push_send.webpush = real_webpush
check("accepted send: sent 1, provider acceptance counted",
      res["sent"] == 1 and M.get("onesrm_push_send_total", outcome="ok") == 1, str(res))
check("provider acceptance is NOT a device receipt (0 receipt rows)",
      S.count_events("zz9999", "receipt", 0) == 0,
      str(S.count_events("zz9999", "receipt", 0)))

# expired endpoint: dead cleanup, subscription gone, counted as dead
M.reset(); reset_log(); sent_jobs.clear()
def dead_batch(jobs, deadline):
    for j in jobs:
        j["outcome"] = {"ok": False, "http_status": 410, "dead": True, "retryable": False}
    sent_jobs.extend(jobs)
    return jobs
res = A._run_tick(now=NOW, conf=CONF_LIVE, send_batch=dead_batch)
check("expired endpoint: dead 1, subscription deleted, sent 0",
      res["dead"] == 1 and res["sent"] == 0 and S.list_subscriptions() == []
      and sval("onesrm_push_tick_items", state="dead") == 1.0, str(res))
S.upsert_subscription("zz9999", "https://fcm.googleapis.com/push/abc", "pk", "au", "Chrome")

# telemetry privacy: literal state labels only — no student, device or content
body = M.render()
check("no PII in the new series",
      "zz9999" not in body and "fcm.googleapis.com" not in body
      and "Lab C-6/7" not in body and "Operating Systems" not in body,
      "render leaked a fixture identifier")
setenv(PUSH_ENABLED=None, PUSH_DRY_RUN=None, PUSH_EXPECTED_MODE=None,
       VAPID_PRIVATE_KEY=None, VAPID_PUBLIC_KEY=None, VAPID_SUBJECT=None)

print("ok  push tick" if not fails else f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
