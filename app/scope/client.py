"""SCOPE backend client — adapter over the vendored `scope_sdk` (0.2.5).

The SDK owns the wire: the `/evarsitywebservice/api/aps1` endpoint, the
double-AES body, the method-number registry and the typed faults. It is the
reverse-engineering artefact, copied verbatim into `scope_sdk/`; upgrade it by
replacing that folder, never by forking it here.

Why an adapter instead of `scope_sdk.Client` directly: OpenSRM keeps the sid in
`users` (migration m018) and syncs ops for an existing session, while the SDK's
`Client.login/call` flow keeps a session file and silently re-logins with a
password held in memory. This module keeps OpenSRM's session model and its
stable surface for `sync.py` and the routes:

  login(netid, password=None) -> {"studentid", "sid", "raw"}
  data_op(op, sid, extra=None) -> the decrypted JSON, envelope stored verbatim

Faults are the SDK's classes under OpenSRM's names, so sync's policy is
unchanged: ScopeAuthError -> one relogin + retry that op; ScopeTransportError ->
abort the run and keep what landed; ScopeError -> permanent op fault (an
unmapped op), stamp a backoff.
"""
import time

from scope_sdk import Client as SDKClient
from scope_sdk import registry as _registry
from scope_sdk.client import ENDPOINT
from scope_sdk.errors import AuthError, ScopeError, TransportError

ScopeAuthError = AuthError
ScopeTransportError = TransportError

__all__ = ["ENDPOINT", "OP_METHODS", "SDK_OPS", "ScopeError", "ScopeAuthError",
           "ScopeTransportError", "login", "data_op"]

# SOAP-era op names (the keys `ops.py` FEATURES uses) -> an op in the SDK
# registry. Numbers now come from the registry, so an SDK drop that renumbers a
# method shows up in `OP_METHODS` instead of silently drifting from a hand-copied
# table. The placement ops (methods 31, 34-41) stay OUT even though the SDK
# registers them: every one needs a jobid/questionid that no FEATURES caller
# supplies, so a sync call would answer HTTP 500 and abort the whole run. They
# keep today's permanent-fault backoff until the placement feature is wired end
# to end.
SDK_OPS = {
    "getStudentLogin": "login",
    "getParentLogin": "parent-login",
    "getPersonalDetails": "me",
    "getFeeDetails": "fees",
    "getFinanceDetails": "finance",
    "getSubjectwiseAttendance": "attendance",
    "getCummulativeAttendance": "attendance-monthly",
    "getInternalMarkDetails": "marks",
    "getHourwiseAttendance": "attendance-hours",
    "getExamDetails": "exam-details",
    "getHostelDetails": "hostel",
    "getTransportDetails": "transport",
    "getLibraryTransaction": "library",
    "getSubjects": "subjects",
    "getViewNotificationListJson": "notifications",
    # These two SOAP names read BACKWARDS, so the number can only be settled by
    # payload shape, never by the name: `getSubCategoryWiseStatus` is the credits
    # op (requiredcredits/acquiredcredits = method 20), while
    # `getProgramSubCategoryWiseSubjects` is the completion rows op (grade/credit/
    # completedmonthandyear = method 19). The registry pins each to its method and
    # `test_scope_client` re-pins the payload shapes, because swapping them
    # renders "0/0 credits earned" while every call still answers 200.
    "getProgramSubCategoryWiseSubjects": "grades-all",
    "getSubCategoryWiseStatus": "credits",
    "getSubCategorySemesterWiseStatus": "credits-semester",
    "getStudentExamProvisionalResult": "results",
    "getStudentExamRevaluationResult": "revaluation",
    "getInternalMarkBreakupDetails": "mark-breakup",
    # Fallback sources for the portal-owned timetable page: 48 is the weekly
    # grid (rowname + h1..h8 + timeformat), 50 is the subjectcode -> name
    # legend. 46/47/49 are empty for normal accounts.
    "getTimetableGrid": "timetable-grid",
    "getTimetableLegend": "timetable-legend",
}
OP_METHODS = {soap: _registry.OPS[sdk].method for soap, sdk in SDK_OPS.items()}
_registry.check()   # a corrupted vendored drop fails at import, not at an op


class _Client(SDKClient):
    """SDK client with OpenSRM's session model.

    `save()` is a no-op because the sid lives in `users`, and `_public_ip()`
    returns "" because the backend accepts an empty `ipaddress` — the SDK would
    otherwise add a public-IP lookup to every op (one extra network hop).
    """

    def save(self):
        pass

    def _public_ip(self):
        return ""


def login(netid, password=None):
    """method 1 -> {"studentid", "sid", "raw"}.

    The password field is deliberately sent EMPTY. The backend checks a password
    only when it is non-empty: empty (or whitespace) returns a valid 96-hex sid,
    while the real password, a wrong one, or the netid itself all come back
    "Invalid NetID or Password". `password` stays accepted and ignored so every
    existing caller keeps working (login/refresh pass the portal password; the
    sync path passes the decrypted one) and a stale stored portal password can
    never break the SCOPE session.
    """
    t0 = time.monotonic()
    c = _Client()
    try:
        c.login(netid.upper(), "")
    except TransportError:
        _record("getStudentLogin", time.monotonic() - t0, "transport_error")
        raise
    except AuthError:
        # A parsed reply that says no: the wire worked, the answer is a refusal.
        _record("getStudentLogin", time.monotonic() - t0, "ok")
        raise
    _record("getStudentLogin", time.monotonic() - t0, "ok")
    raw = c.profile if isinstance(c.profile, dict) else {}
    # The login payload carries studentid 0; the real numeric id is in method 6
    # (`me`). Nothing reads scope_studentid today, so store "" rather than 0.
    studentid = raw.get("studentid")
    return {"studentid": "" if not studentid else str(studentid),
            "sid": str(c.sid), "raw": raw}


def data_op(op, sid, extra=None):
    """One data op on an existing sid -> the decrypted JSON (dict or list).

    The SDK builds the payload ({methodnumber, studentid, accesstoken, **extra,
    **device}) and re-asserts methodnumber/studentid/accesstoken after `extra`,
    so a caller dict cannot retarget the op or the authenticated identity (the
    method 28 write op is not in the registry at all).
    """
    method = OP_METHODS.get(op)
    if method is None:
        raise ScopeError(f"permanent: no methodnumber known for {op} on this transport")
    t0 = time.monotonic()
    c = _Client()
    c.sid = sid
    try:
        out = c.call(method, extra or {})
    except TransportError:
        _record(op, time.monotonic() - t0, "transport_error")
        raise
    _record(op, time.monotonic() - t0, "ok")
    return out


def _record(op, seconds, outcome):
    """One SCOPE round trip into metrics. Labels stay bounded: `op` is the fixed
    op-name set (~23 names) and outcome is one of three literals — never a netid,
    never a fault string (PII-free by construction). HTTP and network faults both
    arrive as TransportError from the SDK, so both label `transport_error`."""
    from .. import metrics
    metrics.inc("opensrm_scope_calls_total", op=op, outcome=outcome)
    metrics.observe("opensrm_scope_call_duration_seconds", seconds, op=op)
