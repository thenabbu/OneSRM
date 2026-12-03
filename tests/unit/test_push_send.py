"""Sender spec with pywebpush mocked (no network): outcomes, dead-endpoint
cleanup signals, retryability, VAPID/TTL/Urgency kwargs, deadline cut-off,
and VAPID subject normalization."""
from pywebpush import WebPushException

from app import push_send as PS


class Resp:
    def __init__(self, code):
        self.status_code = code


SUB = {"id": 5, "netid": "zz9999", "endpoint": "https://fcm.googleapis.com/x/y",
       "p256dh": "BKx", "auth": "au"}


def job():
    return {"sub": SUB, "row_id": 9, "payload": {"title": "t", "body": "b"}, "ttl": 600}


def test_success_forwards_rfc_kwargs(monkeypatch):
    seen = {}

    def fake_ok(subscription_info, data, vapid_private_key=None, vapid_claims=None,
                ttl=None, headers=None, timeout=None, **kw):
        seen.update({"info": subscription_info, "data": data, "key": vapid_private_key,
                     "claims": vapid_claims, "ttl": ttl, "headers": headers, "timeout": timeout})
        return Resp(201)

    monkeypatch.setattr(PS, "webpush", fake_ok)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "FAKEPRIV")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:navya@example.com")
    out = PS.send_one(job())["outcome"]
    assert out == {"ok": True, "http_status": 201, "dead": False, "retryable": False}
    assert seen["info"]["endpoint"].startswith("https://")
    assert seen["info"]["keys"]["p256dh"] == "BKx"
    assert seen["ttl"] == 600
    assert seen["headers"] == {"Urgency": "high"}
    assert seen["timeout"] == PS.SEND_TIMEOUT
    assert seen["claims"]["sub"].startswith("mailto:")
    assert seen["key"] == "FAKEPRIV"
    assert '"title"' in seen["data"]


def test_dead_subscription_is_not_retried(monkeypatch):
    class DeadExc(WebPushException):
        status_code = 410

    def fake_410(**kw):
        raise DeadExc("gone")

    monkeypatch.setattr(PS, "webpush", fake_410)
    out = PS.send_one(job())["outcome"]
    assert out["dead"] is True
    assert out["retryable"] is False
    assert out["http_status"] == 410


def test_server_error_is_retryable(monkeypatch):
    class SvExc(WebPushException):
        status_code = 503

    def fake_503(**kw):
        raise SvExc("unavailable")

    monkeypatch.setattr(PS, "webpush", fake_503)
    out = PS.send_one(job())["outcome"]
    assert out["retryable"] is True
    assert out["dead"] is False


def _exc(code):
    return type(f"E{code}", (WebPushException,), {"status_code": code})("bad")


def test_429_retryable(monkeypatch):
    monkeypatch.setattr(PS, "webpush", lambda **kw: (_ for _ in ()).throw(_exc(429)))
    assert PS.send_one(job())["outcome"]["retryable"] is True


def test_400_not_retryable(monkeypatch):
    monkeypatch.setattr(PS, "webpush", lambda **kw: (_ for _ in ()).throw(_exc(400)))
    assert PS.send_one(job())["outcome"]["retryable"] is False


def test_transport_error_retryable(monkeypatch):
    def fake_timeout(**kw):
        raise TimeoutError("slow")

    monkeypatch.setattr(PS, "webpush", fake_timeout)
    out = PS.send_one(job())["outcome"]
    assert out["retryable"] and out.get("error") == "TimeoutError"


def test_batch_skips_when_deadline_passed(monkeypatch):
    called = []
    monkeypatch.setattr(PS, "send_one", lambda j: called.append(j) or j)
    res = PS.send_batch([job(), job()], deadline=-1)
    assert len(res) == 2
    assert all(r["outcome"]["reason"] == "deadline" for r in res)
    assert called == []


def test_batch_sends_before_deadline(monkeypatch):
    called = []
    monkeypatch.setattr(PS, "send_one", lambda j: called.append(j) or j)
    PS.send_batch([job()], deadline=__import__("time").monotonic() + 5)
    assert len(called) == 1


def test_subject_bare_email_is_prefixed(monkeypatch):
    """Regression: a bare (non-URI) VAPID_SUBJECT must be normalized to
    mailto: before it reaches py_vapid, else signing dies with
    "Missing 'sub'" before any HTTP (prod incident 2026-10-05)."""
    sent = []
    monkeypatch.setattr(PS, "webpush", lambda **kw: (sent.append(kw), Resp(201))[1])
    work = {"sub": {"endpoint": "https://fcm.googleapis.com/x", "p256dh": "B", "auth": "a"},
            "payload": {"title": "t", "body": "b"}, "ttl": 60}

    monkeypatch.setenv("VAPID_SUBJECT", "128571614+dev@example.com")
    PS.send_one(work)
    assert sent[0]["vapid_claims"]["sub"] == "mailto:128571614+dev@example.com"

    monkeypatch.setenv("VAPID_SUBJECT", "mailto:kept@example.com")
    sent.clear()
    PS.send_one(work)
    assert sent[0]["vapid_claims"]["sub"] == "mailto:kept@example.com"

    monkeypatch.setenv("VAPID_SUBJECT", "mailto:spaced@example.com  \n")
    sent.clear()
    PS.send_one(work)
    assert sent[0]["vapid_claims"]["sub"] == "mailto:spaced@example.com"
