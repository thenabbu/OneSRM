"""User endpoints spec: 401 style, config/status, subscribe validation +
DB rate limits, settings validation, test-push gating/rate/dead-cleanup,
receipts. pywebpush is mocked (no network)."""
import json

import pytest

PERSONAL = {"Program": "Computer Science and Engineering Cloud Computing [B.Tech]",
            "Batch": "2025", "Semester": "III SEMESTER", "Section": "A"}
SUB_OK = {"endpoint": "https://fcm.googleapis.com/push/one",
          "keys": {"p256dh": "BKx", "auth": "au"},
          "ua_label": "Chrome Android"}


@pytest.fixture
def api(app):
    c = app.db()
    for n in ("zz9999", "aa1111", "bb2222"):
        c.execute("INSERT OR REPLACE INTO users(netid, password, personal_details_json, last_fetch) "
                  "VALUES(?, 'unused', ?, 0)", (n, json.dumps(PERSONAL)))
    c.commit()
    c.close()
    cl = app.app.test_client()
    toks = {n: app.make_session_token(n) for n in ("zz9999", "aa1111", "bb2222")}

    def as_user(n):
        cl.set_cookie("srm_session", toks[n])

    return app, cl, as_user


@pytest.fixture
def configured(api, monkeypatch):
    app, cl, as_user = api
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "PUBKEY")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "PRIVKEY")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:x@y.z")
    monkeypatch.setenv("PUSH_ENABLED", "1")
    return api


# ── 1) auth: every endpoint 401s when logged out ──────────────────────
@pytest.mark.parametrize("path,meth", [
    ("/api/push/status", "GET"),
    ("/api/push/subscribe", "POST"),
    ("/api/push/unsubscribe", "POST"),
    ("/api/push/settings", "POST"),
    ("/api/push/test", "POST"),
    ("/api/push/receipt", "POST"),
])
def test_requires_auth(api, path, meth):
    _, cl, _ = api
    r = cl.open(path, method=meth, json={})
    assert r.status_code == 401 and r.get_json() == {"ok": False, "error": "not logged in"}, \
        str(r.get_json())


# ── 2) status before configuration ────────────────────────────────────
def test_unconfigured_status_and_subscribe(api):
    _, cl, as_user = api
    as_user("zz9999")
    r = cl.get("/api/push/status").get_json()
    assert r["configured"] is False and r["vapid_public_key"] == "" \
        and r["subscription"] is None, str(r)
    r = cl.post("/api/push/subscribe", json=SUB_OK)
    assert r.status_code == 409, str(r.get_json())


# ── 3) configure (fake keys — no real send happens, sender is mocked) ─
def test_configured_status(configured):
    _, cl, as_user = configured
    as_user("zz9999")
    r = cl.get("/api/push/status").get_json()
    assert r["configured"] is True and r["vapid_public_key"] == "PUBKEY", str(r)
    assert r["lead_choices"] == [5, 10, 15, 30], str(r["lead_choices"])


# ── 4) subscribe: validation + happy path ─────────────────────────────
def test_subscribe_validation_and_happy_path(configured):
    _, cl, as_user = configured
    as_user("zz9999")
    r = cl.post("/api/push/subscribe", data="not json", content_type="text/plain")
    assert r.status_code == 400, str(r.status_code)
    r = cl.post("/api/push/subscribe",
                json={"endpoint": "ftp://x", "keys": {"p256dh": "a", "auth": "b"}})
    assert r.status_code == 400, str(r.get_json())
    r = cl.post("/api/push/subscribe", json={"endpoint": "https://x"})
    assert r.status_code == 400, str(r.status_code)
    r = cl.post("/api/push/subscribe", json=SUB_OK)
    j = r.get_json()
    assert r.status_code == 200 and j["ok"] and len(j["endpoint_hash"]) == 12, str(j)
    r = cl.get("/api/push/status").get_json()
    assert r["subscription"] is not None and r["endpoint_hash"] == j["endpoint_hash"] \
        and r["subscription"]["enabled"] is True \
        and r["subscription"]["lead_minutes"] == 10, str(r)


# ── 5) subscribe DB rate limit (10/hour) ──────────────────────────────
def test_subscribe_device_cap(configured):
    _, cl, as_user = configured
    as_user("aa1111")
    codes = []
    for i in range(11):
        codes.append(cl.post(
            "/api/push/subscribe",
            json={"endpoint": f"https://fcm.googleapis.com/push/{i}",
                  "keys": {"p256dh": "a", "auth": "b"}}).status_code)
    # audit run-1 #11: 8-device row cap now binds before the 10/hour event cap
    assert codes == [200] * 8 + [429] * 3, str(codes)


# ── 6) settings: validation + effect ──────────────────────────────────
def test_settings_validation_and_effect(configured):
    _, cl, as_user = configured
    as_user("zz9999")
    cl.post("/api/push/subscribe", json=SUB_OK)
    assert cl.post("/api/push/settings", json={"lead_minutes": 7}).status_code == 400
    assert cl.post("/api/push/settings", json={"enabled": "yes"}).status_code == 400
    assert cl.post("/api/push/settings", json={}).status_code == 400
    r = cl.post("/api/push/settings", json={"lead_minutes": 15, "enabled": True})
    assert r.get_json() == {"ok": True, "updated": 1}, str(r.get_json())
    st = cl.get("/api/push/status").get_json()
    assert st["subscription"]["lead_minutes"] == 15, str(st["subscription"])
    assert st["subscription"]["notify_reminders"] is True \
        and st["subscription"]["notify_exams"] is True, str(st["subscription"])
    assert cl.post("/api/push/settings",
                   json={"notify_reminders": "yes"}).status_code == 400
    assert cl.post("/api/push/settings", json={"notify_exams": 1}).status_code == 400
    r = cl.post("/api/push/settings", json={"notify_reminders": False})
    assert r.get_json() == {"ok": True, "updated": 1}, str(r.get_json())
    st = cl.get("/api/push/status").get_json()
    assert st["subscription"]["notify_reminders"] is False \
        and st["subscription"]["notify_exams"] is True, str(st["subscription"])


def test_settings_without_subscription_404(configured):
    _, cl, as_user = configured
    as_user("bb2222")
    assert cl.post("/api/push/settings", json={"lead_minutes": 5}).status_code == 404


# ── 7) unsubscribe ────────────────────────────────────────────────────
def test_unsubscribe(configured):
    _, cl, as_user = configured
    as_user("zz9999")
    cl.post("/api/push/subscribe", json=SUB_OK)
    r = cl.post("/api/push/unsubscribe", json={"endpoint": "https://nope"})
    assert r.get_json()["removed"] is False, str(r.get_json())
    r = cl.post("/api/push/unsubscribe", json={"endpoint": SUB_OK["endpoint"]})
    assert r.get_json()["removed"] is True, str(r.get_json())
    assert cl.get("/api/push/status").get_json()["subscription"] is None


# ── 8) test push: gating, rate, dead cleanup (sender mocked) ──────────
def test_test_push_gating_rate_and_dead_cleanup(configured, monkeypatch):
    app, cl, as_user = configured
    as_user("zz9999")
    monkeypatch.delenv("PUSH_ENABLED", raising=False)
    r = cl.post("/api/push/test")
    assert r.status_code == 403, str(r.get_json())
    monkeypatch.setenv("PUSH_ENABLED", "1")
    monkeypatch.setenv("PUSH_ALLOW_NETIDS", "zz9990")
    r = cl.post("/api/push/test")
    assert r.status_code == 403, str(r.get_json())
    monkeypatch.delenv("PUSH_ALLOW_NETIDS", raising=False)
    r = cl.post("/api/push/test")
    assert r.status_code == 400, str(r.get_json())

    cl.post("/api/push/subscribe", json=SUB_OK)
    send_calls = []

    def fake_send(job):
        send_calls.append(job)
        job["outcome"] = {"ok": True, "http_status": 201, "dead": False, "retryable": False}
        return job

    monkeypatch.setattr(app.push_send, "send_one", fake_send)
    r = cl.post("/api/push/test")
    j = r.get_json()
    assert r.status_code == 200 and j["ok"] and len(j["test_id"]) == 32, str(j)
    assert send_calls[0]["payload"]["test_id"] == j["test_id"] \
        and send_calls[0]["payload"]["tag"].startswith("test-"), str(send_calls[0]["payload"])

    # dead endpoint on a test push -> subscription deleted, 410
    def fake_dead(job):
        job["outcome"] = {"ok": False, "http_status": 410, "dead": True, "retryable": False}
        return job

    monkeypatch.setattr(app.push_send, "send_one", fake_dead)
    r = cl.post("/api/push/test")
    assert r.status_code == 410 \
        and cl.get("/api/push/status").get_json()["subscription"] is None, str(r.get_json())

    # re-subscribe, then hit the 3/hour cap
    cl.post("/api/push/subscribe", json=SUB_OK)
    monkeypatch.setattr(app.push_send, "send_one", fake_send)
    assert cl.post("/api/push/test").status_code == 200
    assert cl.post("/api/push/test").status_code == 429


# ── 9) receipts ───────────────────────────────────────────────────────
def test_receipts(api):
    from app import push_store as S

    _, cl, as_user = api
    as_user("zz9999")
    assert cl.post("/api/push/receipt", json={"test_id": "xyz"}).status_code == 400
    good_id = "a" * 32
    assert cl.post("/api/push/receipt", json={"test_id": good_id}).get_json() == {"ok": True}
    assert S.count_events("zz9999", "receipt", 0) == 1
    for _ in range(29):
        cl.post("/api/push/receipt", json={"test_id": good_id})
    assert cl.post("/api/push/receipt", json={"test_id": good_id}).status_code == 429