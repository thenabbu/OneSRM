"""Sync-cache suite — SYNC_MIN_INTERVAL_S window + per-netid single flight
on /api/refresh.

Offline: fetch_attendance is stubbed wherever a sync must really run; the
portal is never touched. Self-contained: the isolated DATA_DIR + seed + mint
cover it. Contract pinned (block A9 PROOF):
  * a refresh inside the window answers {ok, cached, age_s} — zero portal
    calls, zero quota charges, one kv line + metrics + usage event
  * expired window / window 0 / never-synced -> a real sync runs; a login
    always syncs, window or not
  * N concurrent refreshes for one netid make exactly ONE portal call:
    joiners wait on the runner's flight, share its result, and the
    per-netid quota moves exactly once (the runner's charge)
  * a joiner whose runner outlives the wait falls back to today's busy 503
"""
import logging
import threading
import time

from tests._seed import mint_token, seed


def _fake():
    """A complete ok sync payload (fault_handling's FAKE_EMPTY shape) with a
    fresh fetch timestamp — persist_sync writes it as users.last_fetch."""
    return {"ok": True, "data": {"courses": [], "monthly": [], "period": None},
            "personal": {}, "photo": "", "courses": [], "marks": [],
            "subjects": {}, "fetched": int(time.time())}


def _prepare(app, monkeypatch, window, last_fetch):
    """Fresh seed: window env, password, and the requested last_fetch."""
    if window is None:
        monkeypatch.delenv("SYNC_MIN_INTERVAL_S", raising=False)
    else:
        monkeypatch.setenv("SYNC_MIN_INTERVAL_S", str(window))
    seed()
    c = app.db()
    c.execute("UPDATE users SET password=?, last_fetch=? WHERE netid='zz9999'",
              (app.encrypt_pw("pw"), last_fetch))
    c.execute("DELETE FROM usage_events WHERE event='sync_cached'")
    c.commit()
    c.close()
    app.metrics.reset()


def _post(app):
    cl = app.app.test_client()
    cl.set_cookie("srm_session", mint_token())
    return cl.post("/api/refresh")


class _Cap(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, r):
        self.records.append(r)


def _with_auth_log(fn):
    cap = _Cap()
    lg = logging.getLogger("opensrm.auth")
    lg.addHandler(cap)
    try:
        return fn(), cap
    finally:
        lg.removeHandler(cap)


def _quota(app):
    return list(app._login_attempts.get("zz9999", []))


# ── 1. a refresh inside the window: cached answer, portal untouched ───
def test_cached_answer_inside_interval(app, monkeypatch):
    _prepare(app, monkeypatch, 600, int(time.time()) - 120)
    calls = []
    monkeypatch.setattr(app, "fetch_attendance",
                        lambda n, p, **kw: (calls.append(n), _fake())[1])
    (r, cap) = _with_auth_log(lambda: _post(app))
    j = r.get_json() or {}
    assert r.status_code == 200 and j.get("ok") is True, r.data[:200]
    assert j.get("cached") is True, f"inside the window the answer must carry cached=true: {j}"
    assert isinstance(j.get("age_s"), int) and 115 <= j["age_s"] <= 130, \
        f"age_s must be ~120 (the seeded last_fetch): {j.get('age_s')}"
    assert calls == [], f"a cache hit must make ZERO portal calls, made: {calls}"
    assert _quota(app) == [], f"cache hits must not move the per-netid quota: {_quota(app)}"
    assert app.metrics.get("opensrm_sync_cached_total") == 1, \
        f"cached answer must bump opensrm_sync_cached_total: {app.metrics.get('opensrm_sync_cached_total')}"
    kv_hits = [getattr(x, "kv", {}) for x in cap.records
               if x.getMessage() == "sync cached"]
    assert any(h.get("netid") == "zz9999" and h.get("window_s") == 600
               and isinstance(h.get("age_s"), int) for h in kv_hits), \
        f"cached answer must log one key=value line (netid/age_s/window_s), got: {kv_hits}"
    c = app.db()
    n = c.execute("SELECT COUNT(*) FROM usage_events WHERE user='zz9999' "
                  "AND event='sync_cached'").fetchone()[0]
    c.close()
    assert n == 1, f"exactly one sync_cached usage event per cached answer, got {n}"


# ── 2. expired window -> the sync really runs (plain ok, no cached) ────
def test_expired_window_runs_sync(app, monkeypatch):
    _prepare(app, monkeypatch, 600, int(time.time()) - 900)
    calls = []
    monkeypatch.setattr(app, "fetch_attendance",
                        lambda n, p, **kw: (calls.append(n), _fake())[1])
    r = _post(app)
    j = r.get_json() or {}
    assert r.status_code == 200 and j.get("ok") is True, r.data[:200]
    assert not j.get("cached"), f"a real sync must not be marked cached: {j}"
    assert calls == ["zz9999"], f"expired window must run exactly one sync: {calls}"


# ── 3. window 0 disables the cache; unset -> data-derived default 300 ──
def test_window_disabled_and_default(app, monkeypatch):
    _prepare(app, monkeypatch, 0, int(time.time()) - 5)   # fresh last_fetch, window off
    calls = []
    monkeypatch.setattr(app, "fetch_attendance",
                        lambda n, p, **kw: (calls.append(n), _fake())[1])
    r = _post(app)
    j = r.get_json() or {}
    assert r.status_code == 200 and j.get("ok") is True and not j.get("cached"), \
        f"SYNC_MIN_INTERVAL_S=0 must disable the window: {j}"
    assert calls == ["zz9999"], f"window 0 must always sync: {calls}"
    monkeypatch.delenv("SYNC_MIN_INTERVAL_S", raising=False)
    assert app._sync_min_interval_s() == 300, "unset env must fall back to the default 300"
    monkeypatch.setenv("SYNC_MIN_INTERVAL_S", "900")
    assert app._sync_min_interval_s() == 900, "integer env must be honoured"
    monkeypatch.setenv("SYNC_MIN_INTERVAL_S", "-5")
    assert app._sync_min_interval_s() == 0, "negative disables like 0"
    monkeypatch.setenv("SYNC_MIN_INTERVAL_S", "abc")
    assert app._sync_min_interval_s() == 300, "non-integer falls back to the default"


# ── 4. N concurrent refreshes -> ONE portal call, quota charged once ───
def test_single_flight_one_portal_call(app, monkeypatch):
    _prepare(app, monkeypatch, 0, int(time.time()) - 99999)   # window off: prove the FLIGHT
    calls = []
    entered = threading.Event()
    release = threading.Event()

    def runner_fetch(n, p, **kw):
        calls.append(n)
        app._charge_rate(n)        # the real quota counter: only a runner charges
        entered.set()
        assert release.wait(30), "test never released the runner"
        return _fake()

    monkeypatch.setattr(app, "fetch_attendance", runner_fetch)
    njoin = 5
    results = {}
    cap = _Cap()
    lg = logging.getLogger("opensrm.auth")
    lg.addHandler(cap)

    def post(tag):
        try:
            r = _post(app)
            results[tag] = (r.status_code, r.get_json() or {})
        except Exception as e:            # noqa: BLE001 — surfaced by the asserts
            results[tag] = ("exc", repr(e))

    try:
        leader = threading.Thread(target=post, args=("leader",))
        leader.start()
        assert entered.wait(10), "runner never reached fetch_attendance"
        joiners = [threading.Thread(target=post, args=(f"j{i}",)) for i in range(njoin)]
        for t in joiners:
            t.start()
        # deterministic barrier: a joiner increments the counter the moment
        # it parks on the runner's flight — release only once they all did
        deadline = time.time() + 10
        while app.metrics.get("opensrm_sync_joined_total") < njoin and time.time() < deadline:
            time.sleep(0.02)
        assert app.metrics.get("opensrm_sync_joined_total") == njoin, \
            f"joiners never parked on the flight: joined={app.metrics.get('opensrm_sync_joined_total')}"
        release.set()
        leader.join(30)
        for t in joiners:
            t.join(30)
        assert not leader.is_alive() and not any(t.is_alive() for t in joiners), "a thread hung"
        assert len(results) == njoin + 1, f"missing responses: {sorted(results)}"
        assert len(calls) == 1, \
            f"{njoin + 1} concurrent refreshes must make ONE portal call, made {len(calls)}: {results}"
        for tag, (code, j) in results.items():
            assert code == 200 and j.get("ok") is True, f"{tag}: {code} {j}"
            assert not j.get("cached"), f"{tag} shares the runner's REAL result, not a cache hit: {j}"
        assert len(_quota(app)) == 1, \
            f"quota must move exactly once (runner only): {len(_quota(app))} entries"
        joined_logs = [getattr(x, "kv", {}) for x in cap.records
                       if x.getMessage() == "sync joined"]
        assert len(joined_logs) == njoin and all(h.get("outcome") == "shared" for h in joined_logs), \
            f"each joiner must log sync joined outcome=shared: {joined_logs}"
    finally:
        lg.removeHandler(cap)
        release.set()


# ── 5. joiner whose runner outlives the wait -> today's busy 503 ───────
def test_flight_timeout_falls_back_to_busy(app, monkeypatch):
    _prepare(app, monkeypatch, 0, int(time.time()) - 99999)
    entered = threading.Event()
    release = threading.Event()

    def slow_fetch(n, p, **kw):
        entered.set()
        assert release.wait(30), "test never released the runner"
        return _fake()

    monkeypatch.setattr(app, "fetch_attendance", slow_fetch)
    monkeypatch.setattr(app, "_SYNC_FLIGHT_WAIT_S", 0.2)
    out = {}

    def post(tag):
        r = _post(app)
        out[tag] = (r.status_code, r.get_json() or {})

    try:
        leader = threading.Thread(target=post, args=("leader",))
        leader.start()
        assert entered.wait(10), "runner never reached fetch_attendance"
        jnr = threading.Thread(target=post, args=("joiner",))
        jnr.start()
        jnr.join(15)
        release.set()
        leader.join(15)
        assert "joiner" in out and "leader" in out, f"missing: {sorted(out)}"
        code, j = out["joiner"]
        assert code == 503 and j.get("ok") is False and "Sync in progress" in str(j.get("error", "")), \
            f"a joiner past the wait must fall back to the busy answer: {code} {j}"
        assert out["leader"][0] == 200 and out["leader"][1].get("ok") is True, \
            f"runner must still succeed: {out['leader']}"
    finally:
        release.set()


# ── 6. a real login always syncs, window or not ────────────────────────
def test_login_always_syncs(app, monkeypatch):
    _prepare(app, monkeypatch, 600, int(time.time()) - 10)   # window satisfied for refresh
    calls = []
    monkeypatch.setattr(app, "fetch_attendance",
                        lambda n, p, **kw: (calls.append(n), _fake())[1])
    cl = app.app.test_client()
    r = cl.post("/api/login", json={"netid": "zz9999", "password": "pw"})
    j = r.get_json() or {}
    assert r.status_code == 200 and j.get("ok") is True, r.data[:200]
    assert calls == ["zz9999"], f"a login with credentials must always sync: {calls}"
    assert "srm_session" in (r.headers.get("Set-Cookie") or ""), "login must set the session cookie"