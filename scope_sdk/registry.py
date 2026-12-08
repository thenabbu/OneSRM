"""One registry for every operation.

shape="typed" -> parser is called on the payload, returns model instances.
shape="alpha" -> shape not yet known; returns Raw(payload) until we learn it.
Switching an alpha op to typed is one line here, nothing else changes.
"""
from dataclasses import dataclass
from typing import Callable, Optional
from . import models as M

@dataclass(frozen=True)
class Op:
    name: str
    method: int
    shape: str                       # typed | alpha
    parser: Optional[Callable] = None
    params: tuple = ()               # params the caller must pass
    hint: str = ""

def _rows(fn):
    return lambda payload: [fn(r) for r in _as_list(payload)]

def _one(fn):
    return lambda payload: fn(_as_dict(payload))

def _as_list(p):
    if isinstance(p, list): return p
    if isinstance(p, dict):
        d = p.get("Data", p)
        return d if isinstance(d, list) else ([d] if d else [])
    return []

def _as_dict(p):
    if isinstance(p, dict):
        d = p.get("Data")
        if isinstance(d, dict):
            return d
        if isinstance(d, list) and len(d) == 1 and isinstance(d[0], dict):
            return d[0]
        return p
    return {}

OPS: dict[str, Op] = {o.name: o for o in (
    Op("login", 1, "alpha", params=("netid", "password"), hint="handled by Client.login"),
    Op("parent-login", 2, "alpha", params=("parentmobilenumeroremailid",), hint="parent session"),
    Op("send-otp", 3, "alpha", params=("parentstudentid", "inputtype", "Studentofficeid")),
    Op("validate-otp", 4, "alpha", params=("parentstudentid", "otp")),
    Op("access-token", 5, "alpha", params=("accesstoken",), hint="MUTATES: registers this session's device + IP on the server (answers 'Device Information Updated Successfully')"),

    Op("me", 6, "typed", _one(M.Student.from_row), hint="personal details"),
    Op("fees", 7, "typed", _rows(M.FeeItem.from_row), hint="fee demand rows"),
    Op("finance", 8, "typed", _rows(M.Receipt.from_row), hint="receipts"),
    Op("attendance", 9, "typed", _rows(M.AttendanceRow.from_row), hint="subject-wise attendance"),
    Op("attendance-monthly", 10, "typed", _rows(M.MonthlyAttendance.from_row)),
    Op("marks", 11, "typed", _rows(M.MarkRow.from_row), hint="internal marks"),
    Op("attendance-hours", 12, "typed", _rows(M.HourRow.from_row), hint="hour-wise register"),
    Op("exam-details", 13, "typed", _rows(M.ExamResult.from_row), hint="results by month"),
    Op("hostel", 14, "alpha"),
    Op("transport", 15, "alpha"),
    Op("library", 16, "alpha", hint="server-only op"),
    Op("subjects", 17, "typed", _rows(M.Subject.from_row)),
    Op("notifications", 18, "alpha"),
    Op("grades-all", 19, "typed", _rows(M.GradeRow.from_row)),
    Op("credits", 20, "typed", _rows(M.CreditRow.from_row)),
    Op("credits-semester", 21, "typed", _rows(M.CreditRow.from_row)),
    Op("results", 22, "alpha", hint="provisional result"),
    Op("revaluation", 23, "alpha"),
    Op("op-24", 24, "alpha"), Op("op-26", 26, "alpha"), Op("op-29", 29, "alpha"),
    Op("placement-jobs", 31, "alpha", params=("jobid",), hint="Alive: 'No data found' with jobid; HTTP 500 without"),
    Op("placement-resume", 34, "alpha", params=("jobid",), hint="Alive: 'Resume attachment Not Found!'"),
    Op("placement-policy", 35, "alpha", params=("jobid",), hint="Alive: 'Student Placement Policy Status Not Found!'"),
    Op("placement-records", 36, "alpha", params=("jobid",), hint="Alive: 'Error while fetching records...'"),
    Op("placement-policy-2", 37, "alpha", params=("jobid",), hint="Alive: same 'Student Placement Policy Status Not Found!' as 35"),
    Op("placement-policy-3", 38, "alpha", params=("jobid", "questionid"), hint="HTTP 500 without questionid"),
    Op("placement-answers", 39, "alpha", params=("jobid", "questionid"), hint="Alive: 'Student Answers Not Found!' with both keys"),
    Op("placement-test-answer", 40, "alpha", params=("jobid", "questionid"), hint="Alive: 'Student Test Answer Not Found!' with both keys"),
    Op("placement-details", 41, "alpha", params=("jobid", "questionid"), hint="Alive: 'Details Not Found!' with both keys"),
    Op("mark-breakup", 45, "typed", _rows(M.MarkBreakupRow.from_row), params=("subjectid",), hint="component marks per subject"),

    # --- 14.6.9 timetable family (replaces the retired JSP). 46/47/49 answer
    # "No ... Timetable ... Found" for a normal account; 48 grid + 50 legend carry the data.
    Op("timetable-student", 46, "alpha", hint="Empty for most accounts"),
    Op("timetable-week", 47, "alpha", hint="Empty for most accounts"),
    Op("timetable-grid", 48, "alpha", hint="Weekly grid: rowname + h1..h8 + timeformat"),
    Op("timetable-details", 49, "alpha", hint="Empty for most accounts"),
    Op("timetable-legend", 50, "alpha", hint="subjectcode -> subjectdesc"),

    # --- found by the method-space scan: valid but empty; 33 answers HTTP 500 (dead).
    Op("op-42", 42, "alpha", hint="Empty: 'No Details found'"),
    Op("op-43", 43, "alpha", hint="Empty: 'No Details found'"),
    Op("op-32", 32, "alpha", hint="Valid but empty: 'Error while fetching...' (the 'placement records' shape)"),

    # --- gated ops found by the three-way sweep: the handler exists and throws NPE without its key.
    # The method space is contiguous 1-50; 28 is the write op and is never registered.
    Op("op-25", 25, "alpha", hint="Gated: HTTP 500 NPE without its required key"),
    Op("op-27", 27, "alpha", hint="Gated: HTTP 500 NPE without its required key"),
    Op("op-30", 30, "alpha", hint="Gated: HTTP 500 NPE without its required key"),
    Op("op-33", 33, "alpha", hint="Gated: HTTP 500 NPE without its required key"),
)}

WRITE_OPS = {28: "placement-willingness"}

def check():
    for name, o in OPS.items():
        assert o.shape in ("typed", "alpha"), name
        assert (o.parser is not None) == (o.shape == "typed"), name
    assert len({o.method for o in OPS.values()}) == len(OPS)

if __name__ == "__main__":
    check(); print(f"OK {len(OPS)} ops ({sum(o.shape=='typed' for o in OPS.values())} typed)")
