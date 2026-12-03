"""push_store spec: migration on a fresh DATA_DIR, portable-SQL enforcement
(AST-based: docstrings/comments excluded, real string literals scanned),
claim/retry/orphan semantics, rebind, rate events."""
import ast
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent


@pytest.fixture
def store():
    from app import push_store
    return push_store


def test_fresh_db_migrates_to_latest(app):
    from app import migrations

    c = app.db()
    ver = c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    c.close()
    assert ver == max(m["version"] for m in migrations._registry), str(ver)
    assert {"push_subscriptions", "push_sent_log", "push_events"} <= tables, str(sorted(tables))


def _code_strings(src):
    tree = ast.parse(src)
    skip = {id(n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip]


FORBIDDEN = ["insert or ignore", "rowid", "pragma", "autoincrement", "last_insert_rowid"]


@pytest.mark.parametrize("label,blob", [
    ("push_store", None),
    ("migration 11", None),
])
def test_portable_sql_only(label, blob):
    if label == "push_store":
        blob = " ".join(_code_strings((REPO / "app" / "push_store.py").read_text()))
    else:
        mig_src = (REPO / "app" / "migrations.py").read_text()
        mig_tree = ast.parse(mig_src)
        m11_src = ast.get_source_segment(
            mig_src,
            [n for n in ast.walk(mig_tree)
             if isinstance(n, ast.FunctionDef) and n.name == "m011_push"][0])
        blob = " ".join(_code_strings(m11_src))
    hits = [t for t in FORBIDDEN if t in blob.lower()]
    assert not hits, str(hits)


def test_same_endpoint_rebinds_to_newest_user(store):
    sub = store.upsert_subscription("aa1111", "https://push.example/ep-1", "pk", "au", "Chrome Android")
    sub2 = store.upsert_subscription("bb2222", "https://push.example/ep-1", "pk2", "au2", "Chrome Android")
    assert sub["netid"] == "aa1111" and sub["lead_minutes"] == 10, str(sub)[:120]
    assert sub2["id"] == sub["id"] and sub2["netid"] == "bb2222", str(sub2["netid"])
    assert len(store.list_subscriptions(enabled_only=False)) == 1


def test_settings_and_unsubscribe(store):
    store.upsert_subscription("bb2222", "https://push.example/ep-1", "pk", "au", "Chrome Android")
    assert store.set_settings("bb2222", enabled=False) == 1
    assert store.list_subscriptions() == []
    assert store.set_settings("bb2222", enabled=True, lead_minutes=15) == 1
    assert store.list_subscriptions()[0]["lead_minutes"] == 15
    assert (store.list_subscriptions()[0]["notify_reminders"] == 1
            and store.list_subscriptions()[0]["notify_exams"] == 1)
    assert store.set_settings("bb2222", notify_reminders=False) == 1
    assert (store.list_subscriptions()[0]["notify_reminders"] == 0
            and store.list_subscriptions()[0]["notify_exams"] == 1)
    assert store.set_settings("bb2222", notify_reminders=True, notify_exams=False) == 1
    assert (store.list_subscriptions()[0]["notify_reminders"] == 1
            and store.list_subscriptions()[0]["notify_exams"] == 0)
    assert store.remove_subscription("aa1111", "https://push.example/ep-1") is False
    assert store.remove_subscription("bb2222", "https://push.example/ep-1") is True


def test_claim_is_at_most_once(store):
    sub = store.upsert_subscription("cc3333", "https://push.example/ep-2", "pk", "au", "Safari iOS")
    sid, today, start = sub["id"], "2026-10-05", int(time.time()) + 600
    assert store.claim_send(sid, today, start, "21CSC202J") is True
    assert store.claim_send(sid, today, start, "21CSC202J") is False
    state = store.sent_state_for(today)
    row = state[(sid, today, start, "21CSC202J")]
    assert row[0] == "claimed" and row[1] == 1, str(state)


def test_failed_retry_and_sent_lifecycle(store):
    sub = store.upsert_subscription("cc3333", "https://push.example/ep-2", "pk", "au", "Safari iOS")
    sid, today, start = sub["id"], "2026-10-05", int(time.time()) + 600
    store.claim_send(sid, today, start, "21CSC202J")
    state = store.sent_state_for(today)
    row_id = state[(sid, today, start, "21CSC202J")][2]

    store.record_send_result(row_id, store.STATUS_FAILED, http_status=503)
    st_fail = store.sent_state_for(today)[(sid, today, start, "21CSC202J")]
    assert st_fail[0] == "failed" and st_fail[1] == 1 and st_fail[2] == row_id, str(st_fail)
    assert store.claim_retry(row_id, 3) is True
    assert store.claim_retry(row_id, 3) is True
    assert store.claim_retry(row_id, 3) is False
    store.record_send_result(row_id, store.STATUS_SENT, http_status=201)
    assert store.claim_retry(row_id, 3) is False
    assert store.sent_state_for(today)[(sid, today, start, "21CSC202J")][0] == "sent"


def test_stale_claim_becomes_orphaned(store):
    sub = store.upsert_subscription("dd4444", "https://push.example/ep-3", "pk", "au", "Firefox")
    today, start = "2026-10-05", int(time.time()) + 600
    store.claim_send(sub["id"], today, start, "21MAB206T")
    assert store.finalize_stale_claims(int(time.time()) - 100) == 0
    n = store.finalize_stale_claims(int(time.time()) + 100)
    st = store.sent_state_for(today)[(sub["id"], today, start, "21MAB206T")]
    assert n == 1 and st[0] == "orphaned", str(st)


def test_rate_limit_events_and_prune(store):
    now = int(time.time())
    for _ in range(3):
        store.record_event("cc3333", "test_push", "evt")
    assert store.count_events("cc3333", "test_push", now - 60) == 3
    assert store.count_events("cc3333", "receipt", now - 60) == 0
    assert store.count_events("zz9999", "test_push", now - 60) == 0
    assert store.count_events("cc3333", "test_push", now + 60) == 0
    store.record_event("cc3333", "test_push", "evt", data={"test_id": "abc"})
    # re-read the clock: `now` was captured before the inserts above, so a
    # second-tick during them left rows at now+1 (>= prune cutoff) — pre-existing flake
    store.prune_events(int(time.time()) + 1)
    assert store.count_events("cc3333", "test_push", 0) == 0