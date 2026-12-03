"""Tick endpoint spec: auth (bare 401), dry-run never claims, allowlist
hold, deadline cut-off + next-tick catch-up, idempotency, concurrent ticks."""
import json
import threading
import time
from datetime import datetime

import pytest

from app.push_calc import IST

PERSONAL = {"Program": "Computer Science and Engineering Cloud Computing [B.Tech]",
            "Batch": "2025", "Semester": "III SEMESTER", "Section": "A"}
NOW = datetime(2026, 10, 5, 9, 25, tzinfo=IST)   # Monday, 5 min before P1
CONF_LIVE = {"enabled": True, "dry_run": False, "allow": set(),
             "tick_secret": "s3kr3t-tick", "private": "PRIV", "public": "PUB",
             "subject": "mailto:a@b.c", "configured": True}


@pytest.fixture
def tick(app, monkeypatch):
    monkeypatch.setenv("PUSH_TICK_SECRET", "s3kr3t-tick")
    c = app.db()
    c.execute("INSERT OR REPLACE INTO users(netid, password, personal_details_json, last_fetch) "
              "VALUES('zz9999', 'unused', ?, 0)", (json.dumps(PERSONAL),))
    gk = app._group_key(PERSONAL)
    c.execute("INSERT OR IGNORE INTO timetable_groups(group_key,program,batch,semester,section) "
              "VALUES(?, 'CSE CC', 2025, 3, 'A')", (gk,))
    gid = c.execute("SELECT id FROM timetable_groups WHERE group_key=?", (gk,)).fetchone()[0]
    c.execute("INSERT INTO timetable_slots(group_id,day,period,subject_code,subject_name,location) "
              "VALUES(?, 'Monday', 1, '21CSC202J', 'Operating Systems', 'Lab C-6/7')", (gid,))
    c.commit()
    c.close()

    from app import push_store as S
    sub = S.upsert_subscription("zz9999", "https://fcm.googleapis.com/push/abc",
                                "pk", "au", "Chrome")
    sent_jobs = []

    def fake_batch(jobs, deadline):
        for j in jobs:
            j["outcome"] = {"ok": True, "http_status": 201, "dead": False,
                            "retryable": False}
        sent_jobs.extend(jobs)
        return jobs

    def reset_log():
        c = app.db()
        c.execute("DELETE FROM push_sent_log")
        c.commit()
        c.close()
        sent_jobs.clear()

    return app, S, sub, sent_jobs, fake_batch, reset_log


# ── HTTP auth ─────────────────────────────────────────────────────────
def test_tick_http_auth(tick, monkeypatch):
    app, _, _, _, _, _ = tick
    cl = app.app.test_client()
    r = cl.post("/internal/push/tick")
    assert r.status_code == 401 and r.data == b"", f"{r.status_code} {r.data!r}"
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "wrong"})
    assert r.status_code == 401 and r.data == b"", f"{r.status_code} {r.data!r}"
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
    assert r.status_code == 200 and r.get_json().get("ok") is True \
        and r.get_json().get("mode") in ("off", "dry-run", "live"), str(r.get_json())
    monkeypatch.delenv("PUSH_TICK_SECRET")
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
    assert r.status_code == 401, str(r.status_code)


# ── dry-run: computes, logs, NEVER claims ─────────────────────────────
def test_off_and_dry_run_never_claim(tick):
    app, S, _, sent_jobs, fake_batch, reset_log = tick
    reset_log()
    res = app._run_tick(now=NOW, conf=dict(CONF_LIVE, enabled=False),
                        send_batch=fake_batch)
    assert res["mode"] == "off" and res["due"] == 1 and res["audited"] == 1, str(res)
    assert res["claimed"] == 0 and len(sent_jobs) == 0 \
        and S.sent_state_for("2026-10-05") == {}, str(res)
    res = app._run_tick(now=NOW, conf=dict(CONF_LIVE, dry_run=True),
                        send_batch=fake_batch)
    assert res["mode"] == "dry-run" and res["due"] == 1 \
        and res["claimed"] == 0 and len(sent_jobs) == 0, str(res)


# ── per-type pref: notify_reminders=0 drops the account before due-calc ──
def test_muted_reminders_excluded(tick):
    app, S, _, sent_jobs, fake_batch, reset_log = tick
    reset_log()
    S.set_settings("zz9999", notify_reminders=False)
    res = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
    assert res["due"] == 0 and res["claimed"] == 0 and len(sent_jobs) == 0 \
        and S.sent_state_for("2026-10-05") == {}, str(res)
    S.set_settings("zz9999", notify_reminders=True)
    res = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
    assert res["due"] == 1, str(res)


# ── live: claim + send + record, then idempotent ──────────────────────
def test_live_claim_send_and_idempotency(tick):
    app, S, _, sent_jobs, fake_batch, reset_log = tick
    reset_log()
    res = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
    assert res["due"] == 1 and res["claimed"] == 1 and res["sent"] == 1, str(res)
    st = S.sent_state_for("2026-10-05")
    assert list(st.values())[0][0] == "sent", str(st)
    assert "in 5 min" in sent_jobs[0]["payload"]["body"] \
        and sent_jobs[0]["payload"]["body"].endswith(" · Lab C-6/7"), \
        str(sent_jobs[0]["payload"])
    assert sent_jobs[0]["ttl"] == 300, str(sent_jobs[0]["ttl"])
    res2 = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
    assert res2["due"] == 0 and res2["claimed"] == 0 and res2["sent"] == 0, str(res2)


# ── allowlist: held without claiming, sends once allowed ──────────────
def test_allowlist_hold_then_send(tick):
    app, S, _, sent_jobs, fake_batch, reset_log = tick
    reset_log()
    res = app._run_tick(now=NOW, conf=dict(CONF_LIVE, allow={"zz9990"}),
                        send_batch=fake_batch)
    assert res["held"] == 1 and res["claimed"] == 0 and not sent_jobs \
        and S.sent_state_for("2026-10-05") == {}, str(res)
    res = app._run_tick(now=NOW, conf=dict(CONF_LIVE, allow={"zz9999"}),
                        send_batch=fake_batch)
    assert res["sent"] == 1 and len(sent_jobs) == 1, str(res)


# ── deadline: skip without claiming -> next tick catches up ───────────
def test_deadline_skip_then_catchup(tick):
    app, S, _, sent_jobs, fake_batch, reset_log = tick
    reset_log()
    res = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch,
                        deadline_s=-1)
    assert res["skipped_deadline"] == 1 and res["claimed"] == 0 \
        and S.sent_state_for("2026-10-05") == {}, str(res)
    res = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
    assert res["sent"] == 1, str(res)


# ── concurrent ticks: exactly one send ────────────────────────────────
def test_concurrent_ticks_exactly_one_send(tick):
    app, _, _, sent_jobs, fake_batch, reset_log = tick
    reset_log()
    gate = threading.Event()

    def slow_batch(jobs, deadline):
        for j in jobs:
            j["outcome"] = {"ok": True, "http_status": 201, "dead": False,
                            "retryable": False}
        sent_jobs.extend(jobs)
        gate.wait(5)          # hold tick A mid-send while tick B runs
        return jobs

    out_a = {}

    def tick_a():
        out_a["res"] = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=slow_batch)

    t = threading.Thread(target=tick_a)
    t.start()
    for _ in range(100):      # wait until A has claimed (inside send_batch)
        if sent_jobs:
            break
        time.sleep(0.05)
    out_b = app._run_tick(now=NOW, conf=CONF_LIVE, send_batch=fake_batch)
    gate.set()
    t.join(5)
    assert out_b["due"] == 0 and out_b["claimed"] == 0, str(out_b)
    assert len(sent_jobs) == 1, str(len(sent_jobs))
    assert out_a.get("res", {}).get("sent") == 1, str(out_a)


# ── dead-man metrics: opensrm_push_tick_total + last-success gauge ──────
# (the observability stack scrapes these; no PII may ever enter a label)
def test_tick_dead_man_metrics(tick, monkeypatch):
    app, _, _, _, _, _ = tick
    from app import metrics as M

    M.reset()
    app._PUSH_TICK_LAST_OK["ts"] = 0.0
    cl = app.app.test_client()

    # a successful authenticated tick bumps outcome=ok and stamps the gauge
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
    got_ok = M.get("opensrm_push_tick_total", outcome="ok")
    assert r.status_code == 200 and got_ok == 1, f"{r.status_code} count={got_ok}"
    assert app._PUSH_TICK_LAST_OK["ts"] > 0, str(app._PUSH_TICK_LAST_OK["ts"])

    # an unauthenticated (wrong secret) tick must NOT move the dead-man signal:
    # an outside prober could otherwise fake scheduler liveness
    before_ok, before_ts = got_ok, app._PUSH_TICK_LAST_OK["ts"]
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "wrong"})
    assert r.status_code == 401 \
        and M.get("opensrm_push_tick_total", outcome="ok") == before_ok \
        and app._PUSH_TICK_LAST_OK["ts"] == before_ts, \
        f"{r.status_code} ok={M.get('opensrm_push_tick_total', outcome='ok')} " \
        f"ts={app._PUSH_TICK_LAST_OK['ts']}"

    # a tick whose _run_tick raises counts outcome=error and does not stamp
    real_run = app._run_tick
    app._PUSH_TICK_LAST_OK["ts"] = 0.0

    def _boom(**kw):
        raise RuntimeError("tick exploded")

    monkeypatch.setattr(app, "_run_tick", _boom)
    r = cl.post("/internal/push/tick", headers={"X-Push-Tick": "s3kr3t-tick"})
    got_err = M.get("opensrm_push_tick_total", outcome="error")
    assert r.status_code == 500 and got_err == 1 \
        and app._PUSH_TICK_LAST_OK["ts"] == 0.0, \
        f"{r.status_code} error={got_err} ts={app._PUSH_TICK_LAST_OK['ts']}"
    monkeypatch.setattr(app, "_run_tick", real_run)


def test_tick_metrics_render_without_pii(tick, monkeypatch):
    app, _, _, _, _, _ = tick
    from app import metrics as M

    monkeypatch.setenv("METRICS_SECRET", "s3kr3t-metrics")
    M.reset()
    M.inc("opensrm_push_tick_total", outcome="ok")
    app._PUSH_TICK_LAST_OK["ts"] = 1792250000.0
    cl = app.app.test_client()
    r = cl.get("/internal/metrics", headers={"X-Metrics-Token": "s3kr3t-metrics"})
    body = r.data.decode() if r.status_code == 200 else ""
    assert r.status_code == 200 \
        and 'opensrm_push_tick_total{outcome="ok"} 1' in body \
        and "opensrm_push_tick_last_success_timestamp_seconds 1792250000.0" in body, \
        f"{r.status_code} {body[:200]!r}"
    assert 'opensrm_push_tick_total{' in body \
        and "netid" not in body and "user=" not in body and "ip=" not in body, \
        "body contains netid/user/ip"