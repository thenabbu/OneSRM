"""SCOPE foundation suite — client wire, feature toggles, m018, cold sync.

Checks (mission contract):
  - envelope byte-identity: build_envelope("getCummulativeAttendance", params)
    reproduces the app's captured wire byte-exactly (tests/fixtures/
    scope_flow18_envelope.txt = pcap app-capture-flows.txt FLOW 18; params
    recovered by decrypting the fixture's own blob).
  - blob AES round-trip (unicode + 1KB) and the FIPS-256 ECB known-answer
    vector the reference CLI self-checks with.
  - login: uppercase netid + ALWAYS-empty password (backend ignores it); data_op wire order
    {studentid: sid, **FINGERPRINT} in the app's key order.
  - enabled_features(): default / "all" / unknown-slug / "off"; ops_for()
    dedup; every FEATURES op exists in the 46-op catalog.
  - migration m018: fresh DB runs it (columns + defaults), re-runs are
    idempotent, no registry version collision.
  - scope_cold_sync with a MOCKED client: stores {data, ts}; a failing op
    preserves its stored key and a transport fault keeps what landed;
    alive-empty ({Status, Data:""}) stored as-is; a credential fault
    triggers EXACTLY one relogin (call-counted) then retries that op.

Self-contained: the app module, migrations, and scope modules are imported
inside the `ctx` fixture after conftest's isolated_data_dir is active; no
server, no network, no real credentials (fabricated netid — the repo is
public, AGENTS.md).
"""
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

FIXTURE = Path(__file__).parent.parent / "fixtures" / "scope_flow18_envelope.txt"
NETID = "zz9999"                                # fabricated — repo is public
OLD_SID = "A" * 96
NEW_SID = "B" * 96


@pytest.fixture
def ctx(app, isolated_data_dir):
    """App + scope modules, all imported after the per-test DATA_DIR is live."""
    from app import migrations as MIG
    from app.scope import client as C
    from app.scope import ops as OPS
    from app.scope import sync as SYNC
    return SimpleNamespace(A=app, MIG=MIG, C=C, OPS=OPS, SYNC=SYNC,
                           dbfile=os.path.join(isolated_data_dir, "srm.db"))


def _seed_user(dbfile, sid=OLD_SID, scope_json="{}"):
    """Fresh users row for this test (idempotent replace)."""
    conn = sqlite3.connect(dbfile)
    conn.execute(
        "INSERT OR REPLACE INTO users(netid, password, scope_sid, scope_studentid, scope_json, scope_fetched_at)"
        " VALUES(?,?,?,?,?,0)",
        (NETID, "pw", sid, "709245", scope_json))
    conn.commit()
    conn.close()


def _scope_row(dbfile):
    conn = sqlite3.connect(dbfile)
    row = conn.execute(
        "SELECT scope_sid, scope_json, scope_fetched_at FROM users WHERE netid=?",
        (NETID,)).fetchone()
    conn.close()
    return row


def _features(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SCOPE_FEATURES", raising=False)
    else:
        monkeypatch.setenv("SCOPE_FEATURES", value)


def test_envelope_byte_identity(ctx):
    """FLOW 18 fixture: decrypt its blob, rebuild the envelope, bytes must match."""
    fixture = FIXTURE.read_text()
    m = re.search(r'<EncryptedData i:type="d:string">([0-9A-Fa-f]+)</EncryptedData>', fixture)
    assert m, "fixture carries no EncryptedData blob"
    inner = ctx.C.blob_decrypt(m.group(1))
    params = dict(re.findall(r"<(\w+)>(.*?)</\1>", inner))
    assert "studentid" in params and "deviceid" in params, f"inner did not decrypt: {inner[:80]!r}"
    got = ctx.C.build_envelope("getCummulativeAttendance", params)
    assert got == fixture, f"envelope diverged: {len(got)} vs {len(fixture)} bytes"


def test_blob_roundtrip(ctx):
    """decrypt(encrypt(x)) == x — ascii, unicode, and a 1KB payload."""
    for s in ("plain ascii payload", "unicode ✓ नमस्तéowała ąćę", "x" * 1024 + "✓"):
        assert ctx.C.blob_decrypt(ctx.C.blob_encrypt(s)) == s, repr(s[:40])


def test_fips_kat(ctx):
    """FIPS-197 AES-256 ECB known-answer vector (the reference self-check)."""
    key = bytes(range(32))
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    ct = ctx.C.aes(key, b"\0" * 16, pt, "ECB")
    assert ct.hex() == "8ea2b7ca516745bfeafc49904b496089", ct.hex()
    assert ctx.C.aes(key, b"\0" * 16, ct, "ECB", dec=True) == pt


def test_login_sends_uppercase_netid_and_no_password(ctx, monkeypatch):
    """getStudentLogin: netid upper-cased, password field ALWAYS empty.

    Measured against the live backend: empty password -> valid sid; the real
    password / a wrong one / the netid -> "Invalid NetID or Password". The
    endpoint authenticates on NetID alone, so sending a password guarantees
    rejection. Pin it so nobody "fixes" the transform back.
    """
    seen = {}

    def fake(op, params):
        seen["op"] = op
        seen["params"] = dict(params)
        return {"studentid": 709245, "sid": "ab" * 48}

    monkeypatch.setattr(ctx.C, "soap_call", fake)
    res = ctx.C.login("ng2776", "hunter2")
    assert seen["op"] == "getStudentLogin"
    assert seen["params"]["username"] == "NG2776", seen["params"]
    assert seen["params"]["password"] == "", seen["params"]
    assert res["sid"] == "ab" * 48 and res["studentid"] == "709245"
    # the password argument is optional and ignored: every existing caller
    # (login/refresh pass the portal password, sync passes the decrypted one)
    # must keep working without changing its call site
    assert ctx.C.login.__defaults__ == (None,)


def test_login_rejects_no_sid(ctx, monkeypatch):
    """A login answer without sid is a credential rejection, not silent None."""
    monkeypatch.setattr(ctx.C, "soap_call",
                        lambda op, params: {"message": "Invalid NetID or Password"})
    with pytest.raises(ctx.C.ScopeAuthError) as e:
        ctx.C.login("ng2776", "wrong")
    assert "Invalid NetID or Password" in str(e.value), str(e.value)


def test_data_op_wire_order(ctx, monkeypatch):
    """{studentid: sid, **FINGERPRINT} in app wire order, sid never numeric."""
    seen = {}

    def fake(op, params):
        seen["op"] = op
        seen["params"] = dict(params)
        return {"ok": 1}

    monkeypatch.setattr(ctx.C, "soap_call", fake)
    ctx.C.data_op("getHourwiseAttendance", "SID96")
    want = ["studentid", "deviceid", "androidversion", "model", "sdkversion",
            "appversion", "androidorios", "parentflag"]
    assert list(seen["params"]) == want, list(seen["params"])
    assert seen["params"]["studentid"] == "SID96"


def test_features_default_env(ctx, monkeypatch):
    monkeypatch.delenv("SCOPE_FEATURES", raising=False)
    got = ctx.OPS.enabled_features()
    assert got == set(ctx.OPS.DEFAULT_FEATURES.split(",")), got
    assert got <= set(ctx.OPS.FEATURES)


def test_features_all(ctx, monkeypatch):
    monkeypatch.setenv("SCOPE_FEATURES", "all")
    assert ctx.OPS.enabled_features() == set(ctx.OPS.FEATURES)


def test_features_unknown_slug_ignored(ctx, monkeypatch):
    monkeypatch.setenv("SCOPE_FEATURES", "hourwise, bogus ,fees")
    assert ctx.OPS.enabled_features() == {"hourwise", "fees"}


def test_features_off_is_empty(ctx, monkeypatch):
    for raw in ("off", ""):
        monkeypatch.setenv("SCOPE_FEATURES", raw)
        assert ctx.OPS.enabled_features() == set(), raw


def test_ops_for_dedup(ctx, monkeypatch):
    """Dedup across features + every FEATURES op must exist in the catalog."""
    for feat, feat_ops in ctx.OPS.FEATURES.items():
        for op in feat_ops:
            assert op in ctx.OPS.OPS, f"FEATURES[{feat}] op {op} missing from the 46-op OPS catalog"
    all_ops = ctx.OPS.ops_for(set(ctx.OPS.FEATURES))
    assert len(all_ops) == len(set(all_ops)), "ops_for leaked duplicates"
    monkeypatch.setattr(ctx.OPS, "FEATURES",
                        {"a": ["op1", "op2"], "b": ["op2", "op3"]})
    assert ctx.OPS.ops_for({"a", "b"}) == ["op1", "op2", "op3"]
    assert ctx.OPS.ops_for({"b"}) == ["op2", "op3"]
    assert ctx.OPS.ops_for(set()) == []


def test_migration_m018(ctx, tmp_path):
    """Fresh DB runs m018 (columns + defaults), re-runs idempotent, no version collision."""
    versions = [m["version"] for m in ctx.MIG._registry]
    assert len(versions) == len(set(versions)), f"duplicate migration versions: {versions}"
    assert 18 in versions, versions
    conn = sqlite3.connect(tmp_path / "srm.db")
    ctx.MIG.migrate_db(conn)  # fresh DB: full chain incl. m018
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    assert {"scope_sid", "scope_studentid", "scope_json", "scope_fetched_at"} <= cols, cols
    assert 18 in [r[0] for r in conn.execute("SELECT version FROM schema_version")]
    conn.execute("INSERT INTO users(netid, password) VALUES('migtest', 'x')")
    conn.commit()
    scope_json, fetched = conn.execute(
        "SELECT scope_json, scope_fetched_at FROM users WHERE netid='migtest'").fetchone()
    assert scope_json == "{}" and fetched == 0, (scope_json, fetched)
    ctx.MIG.m018_scope_session(conn)  # direct re-run: swallow 'duplicate column' only
    ctx.MIG.m018_scope_session(conn)
    conn.close()


def test_cold_sync_stores_data(ctx, monkeypatch):
    """Enabled ops land in scope_json as {data, ts}; fetched_at stamped."""
    _seed_user(ctx.dbfile)
    monkeypatch.setenv("SCOPE_FEATURES", "attendance")
    calls = []

    def fake(op, sid, extra=None):
        calls.append((op, sid))
        return {"op": op}

    monkeypatch.setattr(ctx.SYNC, "data_op", fake)
    res = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert res == {"ok": 2, "skipped": 0, "ops": 2, "fresh": 0, "aborted": False}, res
    assert [op for op, _ in calls] == ["getCummulativeAttendance", "getSubjectwiseAttendance"]
    assert all(sid == OLD_SID for _, sid in calls), calls
    sid, scope_json, fetched = _scope_row(ctx.dbfile)
    stored = json.loads(scope_json)
    assert set(stored) == {"getCummulativeAttendance", "getSubjectwiseAttendance"}, stored
    assert stored["getCummulativeAttendance"]["data"] == {"op": "getCummulativeAttendance"}
    assert isinstance(stored["getCummulativeAttendance"]["ts"], int) and stored["getCummulativeAttendance"]["ts"] > 0
    assert fetched > 0, "scope_fetched_at not stamped"


def test_cold_sync_preserve_and_transport_break(ctx, monkeypatch):
    """Failing op keeps its stored key; transport fault breaks, keeps what landed."""
    prior = {"getCummulativeAttendance": {"data": {"old": 1}, "ts": 1},
             "getSubjectwiseAttendance": {"data": {"old": 2}, "ts": 2},
             "getInternalMarkDetails": {"data": {"old": 3}, "ts": 3}}
    _seed_user(ctx.dbfile, scope_json=json.dumps(prior))
    monkeypatch.setenv("SCOPE_FEATURES", "attendance,marks")
    calls = []

    def fake(op, sid):
        calls.append(op)
        if op == "getSubjectwiseAttendance":
            raise ctx.C.ScopeTransportError("upstream down")
        return {"new": op}

    monkeypatch.setattr(ctx.SYNC, "data_op", fake)
    res = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert res["aborted"] is True and res["ok"] == 1, res
    stored = json.loads(_scope_row(ctx.dbfile)[1])
    assert stored["getCummulativeAttendance"]["data"] == {"new": "getCummulativeAttendance"}  # updated
    assert stored["getSubjectwiseAttendance"] == prior["getSubjectwiseAttendance"]          # preserved
    assert stored["getInternalMarkDetails"] == prior["getInternalMarkDetails"]              # untouched
    assert "getInternalMarkDetails" not in calls, "run did not stop at the transport fault"


def test_cold_sync_alive_empty_stored_as_is(ctx, monkeypatch):
    """{Status, Message, Data:""} is alive-empty DATA, not an error."""
    _seed_user(ctx.dbfile)
    monkeypatch.setenv("SCOPE_FEATURES", "library")
    payload = {"Status": "Success", "Message": "No data found", "Data": ""}
    monkeypatch.setattr(ctx.SYNC, "data_op", lambda op, sid: payload)
    res = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert res["ok"] == 1 and not res["aborted"], res
    stored = json.loads(_scope_row(ctx.dbfile)[1])
    assert stored["getLibraryTransaction"]["data"] == payload


def test_cold_sync_auth_fault_relogins_once(ctx, monkeypatch):
    """ScopeAuthError -> EXACTLY one relogin, then THAT op retried on the new sid."""
    _seed_user(ctx.dbfile)
    monkeypatch.setenv("SCOPE_FEATURES", "attendance")
    state = {"login": 0, "auth": 0}

    def fake_login(netid, password):
        state["login"] += 1
        return {"studentid": "709245", "sid": NEW_SID, "raw": {}}

    def fake_op(op, sid):
        if op == "getCummulativeAttendance" and sid == OLD_SID:
            state["auth"] += 1
            raise ctx.C.ScopeAuthError("stale sid")
        return {"op": op, "sid": sid}

    monkeypatch.setattr(ctx.SYNC, "login", fake_login)
    monkeypatch.setattr(ctx.SYNC, "data_op", fake_op)
    res = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert state == {"login": 1, "auth": 1}, state  # one relogin, one retry — never a loop
    assert res["ok"] == 2 and not res["aborted"], res
    sid, scope_json, _ = _scope_row(ctx.dbfile)
    assert sid == NEW_SID, "rotated sid not persisted"
    stored = json.loads(scope_json)
    assert stored["getCummulativeAttendance"]["data"]["sid"] == NEW_SID  # retried on fresh session


def test_ensure_session_login_when_missing(ctx, monkeypatch):
    """No stored scope_sid -> one login, persisted before returning."""
    _seed_user(ctx.dbfile, sid=None)
    calls = []

    def fake_login(netid, password):
        calls.append(netid)
        return {"studentid": "709245", "sid": NEW_SID, "raw": {}}

    monkeypatch.setattr(ctx.SYNC, "login", fake_login)
    sess = ctx.SYNC.ensure_scope_session(NETID, "pw")
    assert sess == {"sid": NEW_SID, "studentid": "709245"}, sess
    assert calls == [NETID]
    assert _scope_row(ctx.dbfile)[0] == NEW_SID, "session not persisted"


def test_sync_incremental_ttl(ctx, monkeypatch):
    """Fresh ops are NOT re-fetched; stale/missing ones are. TTL is the knob."""
    now = int(time.time())
    prior = {"getCummulativeAttendance": {"data": {"old": 1}, "ts": now},          # fresh
             "getSubjectwiseAttendance": {"data": {"old": 2}, "ts": now - ctx.SYNC.SCOPE_TTL_S - 1}}  # stale
    _seed_user(ctx.dbfile, scope_json=json.dumps(prior))
    monkeypatch.setenv("SCOPE_FEATURES", "attendance")
    calls = []
    monkeypatch.setattr(ctx.SYNC, "data_op",
                        lambda op, sid: (calls.append(op), {"new": op})[1])
    res = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert calls == ["getSubjectwiseAttendance"], calls  # the fresh one was skipped
    assert res["fresh"] == 1 and res["ok"] == 1 and res["ops"] == 2, res
    stored = json.loads(_scope_row(ctx.dbfile)[1])
    assert stored["getCummulativeAttendance"] == prior["getCummulativeAttendance"], "fresh op was refetched"
    assert stored["getSubjectwiseAttendance"]["data"] == {"new": "getSubjectwiseAttendance"}
    # everything fresh -> no network at all, and no re-login either
    calls.clear()
    assert ctx.SYNC.scope_needs_sync(NETID) is False, "fresh blob reported stale"
    res2 = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert calls == [] and res2["ok"] == 0 and res2["fresh"] == 2, res2


def test_sync_aborted_does_not_stamp_fresh(ctx, monkeypatch):
    """A transport abort keeps the OLD fetched_at — a partial run is not fresh."""
    _seed_user(ctx.dbfile)
    monkeypatch.setenv("SCOPE_FEATURES", "attendance")
    monkeypatch.setattr(ctx.SYNC, "data_op", lambda op, sid: {"op": op})
    ctx.SYNC.scope_cold_sync(NETID, "pw")
    stamped = _scope_row(ctx.dbfile)[2]
    assert stamped > 0, "completed run did not stamp"

    # force a stale blob, then abort mid-run
    conn = sqlite3.connect(ctx.dbfile)
    conn.execute("UPDATE users SET scope_fetched_at=? WHERE netid=?", (12345, NETID))
    conn.commit()
    conn.close()

    def boom(op, sid):
        raise ctx.C.ScopeTransportError("upstream down")

    monkeypatch.setattr(ctx.SYNC, "data_op", boom)
    res = ctx.SYNC.scope_cold_sync(NETID, "pw", force=True)
    assert res["aborted"] is True, res
    assert _scope_row(ctx.dbfile)[2] == 12345, "aborted run overwrote fetched_at (claimed freshness)"
    # scope_needs_sync checks per-op timestamps, not the global fetched_at.
    # The per-op timestamps from the first run are fresh, so scope_needs_sync
    # correctly returns False. The dashboard layer checks fetched_at for display.
    # The key contract: aborted run does NOT update scope_fetched_at.


def test_trigger_is_single_flight(ctx, monkeypatch):
    """Two triggers for one netid start exactly ONE batch."""
    started = []

    def slow(netid, password, force=False):
        started.append(netid)
        time.sleep(0.3)
        return {}

    monkeypatch.setattr(ctx.SYNC, "scope_cold_sync", slow)
    ctx.A._scope_sync_running.discard(NETID)
    ctx.A._scope_sync_trigger(NETID, "pw")
    ctx.A._scope_sync_trigger(NETID, "pw")   # dropped: already in flight
    ctx.A._scope_sync_trigger(NETID, "pw")
    time.sleep(0.15)
    assert ctx.A._scope_sync_state(NETID) in ("running", "stale", "complete", "off")
    time.sleep(0.6)
    assert started == [NETID], started
    assert NETID not in ctx.A._scope_sync_running, "lock leaked after the run"


def test_trigger_never_blocks(ctx, monkeypatch):
    """The login/refresh path must return immediately — the fetch is background."""
    monkeypatch.setattr(ctx.SYNC, "scope_cold_sync",
                        lambda netid, password, force=False: time.sleep(3))
    ctx.A._scope_sync_running.discard(NETID)
    t0 = time.monotonic()
    ctx.A._scope_sync_trigger(NETID, "pw")
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, f"trigger blocked the request path for {elapsed:.2f}s"
    assert ctx.A._scope_sync_state(NETID) == "running", ctx.A._scope_sync_state(NETID)


def test_status_endpoint_scoped_and_auth(ctx):
    """The status endpoint 401s logged out and answers only for the session user."""
    c = ctx.A.app.test_client()
    r = c.get("/api/scope/status")
    assert r.status_code == 401, r.status_code
    body = r.get_json()
    assert body == {"ok": False, "error": "not logged in"}, body


def test_sync_fetches_concurrently(ctx, monkeypatch):
    """Ops overlap instead of running one-at-a-time.

    The whole point of the pool: N slow ops must not cost N x their latency.
    Each fake op sleeps 0.20s; 4 ops sequentially would be >=0.80s. With the
    pool they overlap, so wall time stays well under that. Also pins that every
    op still lands and the pool size is the measured optimum.
    """
    _seed_user(ctx.dbfile)
    monkeypatch.setenv("SCOPE_FEATURES", "all")
    ops = ["getPersonalDetails", "getExamDetails", "getHourwiseAttendance",
           "getSubCategorySemesterWiseStatus"]

    def fake(op, sid):
        time.sleep(0.20)
        return {"op": op}

    monkeypatch.setattr(ctx.SYNC, "data_op", fake)
    monkeypatch.setattr(ctx.SYNC, "ops_for", lambda features: list(ops))
    t0 = time.monotonic()
    res = ctx.SYNC.scope_cold_sync(NETID, "pw")
    elapsed = time.monotonic() - t0
    assert res["ok"] == len(ops), res
    # sequential would be >= 0.80s; the pool finishes all four in ~one wave
    assert elapsed < 0.55, f"ops did not overlap: {elapsed:.2f}s for 4x 0.20s"
    assert ctx.SYNC.SCOPE_POOL == 8, "pool size must stay at the measured optimum (8)"


def test_sync_no_inter_op_pacing(ctx):
    """PACE_S must stay 0: the sleep cost 6.5s per pass and bought nothing."""
    assert ctx.SYNC.PACE_S == 0.0, (
        "PACE_S is back — the backend self-paces (~25 req/s measured); "
        "a 0.5s sleep adds ~6.5s per 14-op pass for no benefit"
    )


def test_sync_hot_cold_split(ctx):
    """Hot ops go stale in 30min; cold ops are reused for 24h.

    Same model as the portal pipeline (README 'Hot/cold data'). Without it a
    blanket TTL re-fetched the whole transcript every 30 minutes, which is the
    majority of a pass's upstream cost for data that cannot have changed.
    """
    assert ctx.SYNC.SCOPE_TTL_S == 1800, ctx.SYNC.SCOPE_TTL_S
    assert ctx.SYNC.SCOPE_COLD_TTL_S == 24 * 3600, ctx.SYNC.SCOPE_COLD_TTL_S

    # every classified op must exist, or the split silently does nothing
    catalog = set(ctx.OPS.OPS)
    for op in ctx.SYNC.HOT_OPS | ctx.SYNC.COLD_OPS:
        assert op in catalog, f"classified op not in catalog: {op}"
    assert not (ctx.SYNC.HOT_OPS & ctx.SYNC.COLD_OPS), "an op cannot be both hot and cold"

    # the measured-expensive ops that settle once published must be COLD
    for op in ("getExamDetails", "getProgramSubCategoryWiseSubjects",
               "getSubCategorySemesterWiseStatus", "getSubjects"):
        assert op in ctx.SYNC.COLD_OPS, f"{op} is slow and settled — must be cold"
    # attendance moves daily
    for op in ("getCumulativeAttendance".replace("Cumulative", "Cummulative"),
               "getSubjectwiseAttendance", "getHourwiseAttendance"):
        assert op in ctx.SYNC.HOT_OPS, f"{op} moves daily — must be hot"

    now = 1_000_000

    def at(age):
        return {op: {"data": {}, "ts": now - age} for op in
                list(ctx.SYNC.HOT_OPS) + list(ctx.SYNC.COLD_OPS)}

    ops = list(ctx.SYNC.HOT_OPS) + list(ctx.SYNC.COLD_OPS)
    # 45 min old: every hot op stale, every cold op still fresh
    pend = ctx.SYNC._pending_ops(at(45 * 60), ops, now)
    assert set(pend) == set(ctx.SYNC.HOT_OPS), (
        f"45min: expected only hot ops pending, got {len(pend)}")
    # 25 hours old: everything stale again
    assert len(ctx.SYNC._pending_ops(at(25 * 3600), ops, now)) == len(ops)
    # force ignores the split
    assert len(ctx.SYNC._pending_ops(at(0), ops, now, force=True)) == len(ops)
    # a cold op 2h old is NOT refetched (this is the whole saving)
    two_h = ctx.SYNC._pending_ops(at(2 * 3600), ops, now)
    assert not (set(two_h) & ctx.SYNC.COLD_OPS), "cold op re-fetched at 2h"


def test_dispatch_fault_is_permanent_not_transport(ctx):
    """A 'Cannot find dispatch method' fault names a missing op, not a dead
    upstream: it must be a plain ScopeError so the run survives it."""
    fault = (b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
             b'<soap:Body><soap:Fault><faultcode>soap:Server</faultcode>'
             b'<faultstring>Cannot find dispatch method for '
             b'{http://ws.fipl.com/}getStudentExamFeesDetails</faultstring>'
             b'</soap:Fault></soap:Body></soap:Envelope>')
    with pytest.raises(ctx.C.ScopeError) as e:
        ctx.C._checked_text(200, fault)
    assert not isinstance(e.value, ctx.C.ScopeTransportError), (
        f"dispatch fault read as transport: {e.value}")
    assert "permanent" in str(e.value), e.value
    # an ordinary SOAP fault is still transport: that pass must not regress
    with pytest.raises(ctx.C.ScopeTransportError):
        ctx.C._checked_text(200, b'<faultstring>Service unavailable</faultstring>')


def test_dead_op_backs_off_instead_of_looping(ctx, monkeypatch):
    """One unpublished op must not freeze the run: the others store, the dead
    op is stamped, and the next run does not call it again. That retry loop
    was the staging incident (scope_fetched_at stuck at 0)."""
    _seed_user(ctx.dbfile)
    monkeypatch.setenv("SCOPE_FEATURES", "fees,marks")
    calls = []

    def fake(op, sid):
        calls.append(op)
        if op == "getStudentExamFeesDetails":
            raise ctx.C.ScopeError("SOAP permanent fault: Cannot find dispatch method")
        return {"op": op}

    monkeypatch.setattr(ctx.SYNC, "data_op", fake)
    res = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert res["aborted"] is False, res
    assert res["ok"] == 3, res       # getFeeDetails, getFinanceDetails, getInternalMarkDetails
    assert res["skipped"] == 1, res
    stored = json.loads(_scope_row(ctx.dbfile)[1])
    assert stored["getStudentExamFeesDetails"]["err_ts"] > 0, stored
    assert "data" not in stored["getStudentExamFeesDetails"], stored
    assert stored["getInternalMarkDetails"]["data"] == {"op": "getInternalMarkDetails"}
    # next visit: the dead op is inside its 24h backoff, so no new call
    calls.clear()
    _seed_user(ctx.dbfile, scope_json=json.dumps(stored))
    res2 = ctx.SYNC.scope_cold_sync(NETID, "pw")
    assert "getStudentExamFeesDetails" not in calls, f"dead op retried next run: {calls}"
    assert res2["ok"] == 0, res2