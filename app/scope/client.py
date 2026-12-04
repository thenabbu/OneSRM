"""SCOPE backend client — the accessendpoint REST transport (SCOPE 14.6.7+).

The SOAP servlet this module used to speak to (`.../StudentAndroid?wsdl`) is
retired: it answers HTTP 404. The app now posts to one encrypted endpoint and
picks the operation with an integer `methodnumber`.

Wire, recovered from a capture of the real app (2026-12-03) and re-proven live
2026-12-04 against ng2776:
  POST https://scopemobileapp.srmist.edu.in/evarsitywebservice/api/student/accessendpoint
  inner = Dart Map.toString()   "{methodnumber: 9, studentid: <sid>, ...}"
  body  = hex( AES(kA,iA, pad( hex( AES(kB,iB, pad(inner)) ) )) )   # B inside, A out
  reply = the same double AES around JSON {Status, Message, Data} or a bare list

`inner` is a Dart map string: keys and values are UNQUOTED. Sending JSON with
quotes makes the server answer its reject sentinel — a fixed 96-hex body that
decrypts ONE layer to 32 ASCII characters, not the envelope.

Faults raise, never return error dicts, so sync can tell three cases apart:
  ScopeAuthError      — the reject sentinel, or a login answer with no sid.
                        Caller re-logins once and retries that op.
  ScopeTransportError — network error, non-200, undecodable ciphertext.
                        Caller aborts the run and keeps what landed.
  ScopeError          — a permanent op fault, e.g. no methodnumber is known for
                        the op. Caller stamps a backoff instead of retrying.

Payload keys did not change with the transport: the live 2026-12-04 sweep and
tests/fixtures/scope-*.json agree field for field, so no view changed.
"""
import json
import time
import urllib.error
import urllib.request

ENDPOINT = "https://scopemobileapp.srmist.edu.in/evarsitywebservice/api/student/accessendpoint"
TIMEOUT_S = 30

# Device block every call carries. The server does not bind these values, but
# every KEY must be present: dropping `ipaddress` makes each data op answer
# {Status: Error} with no data (measured 2026-12-04). An empty IP is accepted,
# so no public-IP lookup is needed.
FINGERPRINT = {
    "ipaddress": "",
    "deviceid": "emu64xa", "androidversion": "14",
    "model": "sdk_gphone64_x86_64", "sdkversion": "34",
    "appversion": "14.6", "androidorios": "1", "parentflag": "0",
}

# AES-256 key/IV pairs recovered from the APK's libapp.so, unchanged since the
# SOAP era (verified live 2026-12-03). Same pair the captured app sends.
KEYS = {"keyA": "am_82Eh.8_dJ)aa/srsud9k6>?SN/m@1",
        "keyB": "bkk5%OcK8^srar!r6RN1B7T@U8sKSud1"}
IVS = {"ivA": "s<it<4PSLDharJ1>", "ivB": "sbgmK4321%aXSEU1"}

# The server's "I did not accept that request" body: 96 hex -> ONE AES layer ->
# this 32-char string (proven live; the app shows "Unexpected Error Occurred").
SENTINEL = "08F99AFAC62D553A10DE4F34DB0C0182"


class ScopeError(Exception):
    """Base for every SCOPE call failure."""


class ScopeAuthError(ScopeError):
    """Credential-shaped reply — the sid is stale/invalid or login was rejected."""


class ScopeTransportError(ScopeError):
    """Network/HTTP/decode fault — the caller aborts the run, keeps stored data."""


# ------------------------------------------------------------ embedded AES
_SBOX = _INV = None


def _init_tables():
    global _SBOX, _INV
    if _SBOX:
        return
    exp = [0] * 512
    log = [0] * 256
    p = 1
    for i in range(255):
        exp[i] = p
        log[p] = i
        p ^= (p << 1) ^ (0x1B if p & 0x80 else 0)
        p &= 0xFF
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    sbox = [0] * 256
    for a in range(1, 256):
        s = exp[255 - log[a]]
        r = s
        for _ in range(4):
            r = ((r << 1) | (r >> 7)) & 0xFF
            s ^= r
        sbox[a] = s ^ 0x63
    sbox[0] = 0x63
    inv = [0] * 256
    for i, v in enumerate(sbox):
        inv[v] = i
    _SBOX, _INV = sbox, inv


def _xt(a):
    a <<= 1
    return (a ^ 0x1B) & 0xFF if a & 0x100 else a


def _expand(key):
    _init_tables()
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _xt(rcon)
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    return w, nr


def _enc_block(w, nr, blk):
    s = [[blk[r + 4 * c] for c in range(4)] for r in range(4)]

    def ark(rd):
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[rd * 4 + c][r]

    def sb():
        for c in range(4):
            for r in range(4):
                s[r][c] = _SBOX[s[r][c]]
        for r in range(1, 4):
            s[r] = s[r][r:] + s[r][:r]

    def mc():
        for c in range(4):
            a = [s[r][c] for r in range(4)]
            s[0][c] = _xt(a[0]) ^ (_xt(a[1]) ^ a[1]) ^ a[2] ^ a[3]
            s[1][c] = a[0] ^ _xt(a[1]) ^ (_xt(a[2]) ^ a[2]) ^ a[3]
            s[2][c] = a[0] ^ a[1] ^ _xt(a[2]) ^ (_xt(a[3]) ^ a[3])
            s[3][c] = (_xt(a[0]) ^ a[0]) ^ a[1] ^ a[2] ^ _xt(a[3])

    ark(0)
    for rd in range(1, nr):
        sb()
        mc()
        ark(rd)
    sb()
    ark(nr)
    return bytes(s[r][c] for c in range(4) for r in range(4))


def _gmul(a, b):
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1)
        b >>= 1
    return r


def _dec_block(w, nr, blk):
    s = [[blk[r + 4 * c] for c in range(4)] for r in range(4)]

    def ark(rd):
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[rd * 4 + c][r]

    def isb():
        for c in range(4):
            for r in range(4):
                s[r][c] = _INV[s[r][c]]
        for r in range(1, 4):
            s[r] = s[r][-r:] + s[r][:-r]

    def imc():
        for c in range(4):
            a = [s[r][c] for r in range(4)]
            s[0][c] = _gmul(a[0], 14) ^ _gmul(a[1], 11) ^ _gmul(a[2], 13) ^ _gmul(a[3], 9)
            s[1][c] = _gmul(a[0], 9) ^ _gmul(a[1], 14) ^ _gmul(a[2], 11) ^ _gmul(a[3], 13)
            s[2][c] = _gmul(a[0], 13) ^ _gmul(a[1], 9) ^ _gmul(a[2], 14) ^ _gmul(a[3], 11)
            s[3][c] = _gmul(a[0], 11) ^ _gmul(a[1], 13) ^ _gmul(a[2], 9) ^ _gmul(a[3], 14)

    ark(nr)
    for rd in range(nr - 1, 0, -1):
        isb()
        ark(rd)
        imc()
    isb()
    ark(0)
    return bytes(s[r][c] for c in range(4) for r in range(4))


def pad7(b, bs=16):
    n = bs - len(b) % bs
    return b + bytes([n]) * n


def unpad7(b):
    return b[:-b[-1]] if b and 1 <= b[-1] <= 16 else b


def aes(key, iv, data, mode, dec=False):
    """AES-256 in the two modes the wire uses (CBC + ECB for the KAT vector).
    The reference CLI carries CTR/CFB/OFB/GCM too — never exercised by this
    backend, dropped here (ponytail: add back the day a mode is needed)."""
    if len(key) not in (16, 24, 32):
        raise ValueError("bad key len")
    w, nr = _expand(key)
    if mode == "ECB":
        f = _dec_block if dec else _enc_block
        return b"".join(f(w, nr, data[i:i + 16]) for i in range(0, len(data), 16))
    if mode == "CBC":
        out = bytearray()
        prev = iv
        for i in range(0, len(data), 16):
            blk = data[i:i + 16]
            if dec:
                d = _dec_block(w, nr, blk)
                out += bytes(a ^ b for a, b in zip(d, prev))
                prev = blk
            else:
                x = bytes(a ^ b for a, b in zip(blk, prev))
                prev = _enc_block(w, nr, x)
                out += prev
        return bytes(out)
    raise ValueError(f"unsupported mode {mode} (port keeps ECB+CBC only)")


# ------------------------------------------------------- operation dispatch
# SOAP-era op name -> `methodnumber`. Op names never touch the wire; only the
# integer does. 1-23 and 45 are the app's own builders, cross-checked against
# live calls. Codes 31-41 answer on the server but have no builder in 14.6.7
# and no confirmed screen, so the placement ops stay OUT: guessing a number
# would store another screen's payload under the wrong key. Unmapped ops raise
# the permanent fault, which makes sync back off instead of retrying forever.
OP_METHODS = {
    "getStudentLogin": 1,
    "getParentLogin": 2,
    "getPersonalDetails": 6,
    "getFeeDetails": 7,
    "getFinanceDetails": 8,
    "getSubjectwiseAttendance": 9,
    "getCummulativeAttendance": 10,
    "getInternalMarkDetails": 11,
    "getHourwiseAttendance": 12,
    "getExamDetails": 13,
    "getHostelDetails": 14,
    "getTransportDetails": 15,
    "getLibraryTransaction": 16,
    "getSubjects": 17,
    "getViewNotificationListJson": 18,
    # These two SOAP names read BACKWARDS, so the number can only be settled by
    # payload shape, never by the name: `getSubCategoryWiseStatus` is the
    # credits op (returns requiredcredits/acquiredcredits = method 20), while
    # `getProgramSubCategoryWiseSubjects` is the completion-rows op (returns
    # grade/credit/completedmonthandyear = method 19). Swapping them renders
    # "0/0 credits earned" for every student (measured 2026-12-04).
    "getProgramSubCategoryWiseSubjects": 19,
    "getSubCategoryWiseStatus": 20,
    "getSubCategorySemesterWiseStatus": 21,
    "getStudentExamProvisionalResult": 22,
    "getStudentExamRevaluationResult": 23,
    "getInternalMarkBreakupDetails": 45,
}


# ---------------------------------------------------------------- wire body
def dart_map(d):
    """Dart `Map.toString()`: `{key: value, ...}` with no quotes anywhere.
    The server parses this shape, not JSON — a quoted key earns the sentinel."""
    return "{" + ", ".join(f"{k}: {v}" for k, v in d.items()) + "}"


def blob_encrypt(inner: str) -> str:
    """hex(AES(kA,iA, pad(hex(AES(kB,iB, pad(inner)))))) — keyB inside, keyA
    outside, uppercase hex at both stages like the captured app body."""
    stage1 = aes(KEYS["keyB"].encode(), IVS["ivB"].encode(), pad7(inner.encode()), "CBC")
    return aes(KEYS["keyA"].encode(), IVS["ivA"].encode(),
               pad7(stage1.hex().upper().encode()), "CBC").hex().upper()


def blob_decrypt(hextext: str) -> str:
    """Reverse of blob_encrypt, A then B (responses are hex in the body)."""
    p1 = unpad7(aes(KEYS["keyA"].encode(), IVS["ivA"].encode(),
                    bytes.fromhex(hextext.strip()), "CBC", dec=True))
    p2 = unpad7(aes(KEYS["keyB"].encode(), IVS["ivB"].encode(),
                   bytes.fromhex(p1.decode("ascii")), "CBC", dec=True))
    return p2.decode("utf-8")


def _blob_decrypt_single(hextext: str) -> str:
    """One layer only — the shape of the reject sentinel, not of a payload."""
    return unpad7(aes(KEYS["keyA"].encode(), IVS["ivA"].encode(),
                      bytes.fromhex(hextext.strip()), "CBC", dec=True)).decode("utf-8", "replace")


def _parse_reply(text: str):
    """Decrypted reply -> parsed JSON. The payload is double-AES; the reject
    sentinel is single-AES, so both layers are tried before giving up."""
    for decrypt in (blob_decrypt, _blob_decrypt_single):
        try:
            payload = decrypt(text)
        except Exception:
            continue
        if payload.strip() == SENTINEL:
            raise ScopeAuthError("backend rejected the request (sentinel body)")
        try:
            return json.loads(payload)
        except ValueError:
            continue
    raise ScopeTransportError(f"undecodable reply: {text[:64]!r}")


# ---------------------------------------------------------------- transport
def _post(payload, op):
    """(reply hex). Network errors raise ScopeTransportError. NO
    Accept-Encoding: gzip — the server gzips and urllib cannot decode it."""
    hdrs = {"Content-Type": "application/json; charset=utf-8",
            "User-Agent": "Dart/3.14 (dart:io)"}
    req = urllib.request.Request(ENDPOINT, data=blob_encrypt(dart_map(payload)).encode(),
                                 method="POST", headers=hdrs)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            out = r.read().decode("utf-8", "replace")
            _record(op, r.status, time.monotonic() - t0, "ok")
            return out
    except urllib.error.HTTPError as e:
        _record(op, e.code, time.monotonic() - t0, "http_error")
        raise ScopeTransportError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        _record(op, 0, time.monotonic() - t0, "transport_error")
        raise ScopeTransportError(f"network: {e}") from e


def _record(op, status, seconds, outcome):
    """One SCOPE round trip into metrics. Labels stay bounded: `op` is the
    fixed op-name set (~23 names) and outcome is one of three literals —
    never a netid, never a fault string (PII-free by construction)."""
    from .. import metrics
    metrics.inc("opensrm_scope_calls_total", op=op, outcome=outcome)
    metrics.observe("opensrm_scope_call_duration_seconds", seconds, op=op)


def rest_call(payload, op):
    """One accessendpoint round trip -> parsed JSON (dict or list).
    Raises ScopeAuthError / ScopeTransportError on fault-shaped replies."""
    return _parse_reply(_post(payload, op))


# ------------------------------------------------------------------ session
def login(netid, password=None):
    """methodnumber 1 -> {"studentid", "sid", "raw"}.

    The password field is deliberately sent EMPTY. The backend checks a
    password only when it is non-empty: empty (or whitespace) returns a valid
    96-hex sid, while the real password, a wrong one, or the netid itself all
    come back "Invalid NetID or Password". A stale stored portal password must
    therefore never be able to break the SCOPE session.

    `password` is accepted and ignored so every existing caller keeps working
    (login/refresh pass the portal password; the sync path passes the
    decrypted one).
    """
    p = {"methodnumber": 1, "username": netid.upper(), "password": "",
         "accesstoken": "x"}
    p.update(FINGERPRINT)
    res = rest_call(p, "getStudentLogin")
    if not isinstance(res, dict):
        raise ScopeAuthError(f"login response not an object: {str(res)[:200]}")
    sid = res.get("sid")
    if not sid:
        msg = res.get("Message") or res.get("message") or res
        raise ScopeAuthError(f"login rejected: {str(msg)[:200]}")
    # The login payload carries studentid 0; the real numeric id is in method 6
    # (`me`). Nothing reads scope_studentid today, so store "" rather than 0.
    studentid = res.get("studentid")
    return {"studentid": "" if not studentid else str(studentid),
            "sid": str(sid), "raw": res}


def data_op(op, sid, extra=None):
    """Data op: the login-issued sid in the `studentid` slot, the device block,
    then any per-op params (`subjectid` for method 45)."""
    method = OP_METHODS.get(op)
    if method is None:
        raise ScopeError(f"permanent: no methodnumber known for {op} on this transport")
    p = {"methodnumber": method, "studentid": sid}
    p.update(FINGERPRINT)
    p.update(extra or {})
    return rest_call(p, op)
