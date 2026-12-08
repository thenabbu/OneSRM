"""Typed models for the operations whose payload shape is known.

Every model keeps `.raw` so callers can reach fields the model does not name.
`from_row` is tolerant: missing keys become None/0, never a crash, because the
server omits fields between semesters.
"""
from dataclasses import dataclass, field
from typing import Any

def _i(v, d=0):
    try: return int(float(str(v).strip()))
    except Exception: return d

def _f(v, d=0.0):
    try: return float(str(v).strip())
    except Exception: return d

@dataclass
class Student:
    name: str = ""
    register_no: str = ""
    student_id: str = ""
    program: str = ""
    semester: str = ""
    semester_id: str = ""
    section: str = ""
    batch: str = ""
    dob: str = ""
    sex: str = ""
    father: str = ""
    mother: str = ""
    address: str = ""
    academic_year: str = ""
    enrollment_date: str = ""
    admitted_date: str = ""
    academic_advisor: str = ""
    faculty_advisor: str = ""
    specialization: str = ""
    photo: str = ""
    office_id: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        if not isinstance(r, dict): return cls(raw={"value": r})
        g = r.get
        return cls(
            name=g("studentname", ""), register_no=g("registerno", ""), student_id=str(g("studentid", "")),
            program=g("program", ""), semester=g("semester", ""), semester_id=str(g("semesterid", "")),
            section=g("sectiondesc", ""), batch=g("batch", ""), dob=g("dob", ""), sex=g("sex", ""),
            father=g("father", ""), mother=g("mother", ""), address=g("address", ""),
            academic_year=g("academicyear", ""), enrollment_date=g("enrollmentdate", ""),
            admitted_date=g("admitteddate", ""), academic_advisor=g("academicadvisor", ""),
            faculty_advisor=g("facultyadvisor", ""), specialization=g("specialization", ""),
            photo=g("studentphoto", ""), office_id=str(g("officeid", "")), raw=r)

@dataclass
class FeeItem:
    head: str = ""
    paid: str = ""
    total: str = ""
    date: str = ""
    year: str = ""
    trailing: str = ""
    raw: Any = None

    @classmethod
    def from_row(cls, r):
        s = r.get("feedetails", "") if isinstance(r, dict) else str(r)
        p = (s.split("##") + [""] * 6)[:6]
        return cls(*p, raw=r)

@dataclass
class Receipt:
    amount: str = ""
    voucher_type: str = ""
    narration: str = ""
    voucher_date: str = ""
    voucher_number: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("amount", ""), r.get("vouchertype", ""), r.get("narration", ""),
                   r.get("voucherdate", ""), r.get("vouchernumber", ""), raw=r)

@dataclass
class AttendanceRow:
    subject_code: str = ""
    subject: str = ""
    present: int = 0
    absent: int = 0
    total: int = 0
    percent: float = 0.0
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("subjectcode", ""), r.get("subjectdesc", ""),
                   _i(r.get("present")), _i(r.get("absent")), _i(r.get("total")),
                   _f(r.get("presentpercentage")), raw=r)

@dataclass
class MonthlyAttendance:
    month: str = ""
    present: int = 0
    absent: int = 0
    medical: int = 0
    od_present: int = 0
    od_absent: int = 0
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("attendancemonthyear", ""), _i(r.get("present")), _i(r.get("absent")),
                   _i(r.get("medical")), _i(r.get("odpresent")), _i(r.get("odabsent")), raw=r)

@dataclass
class HourRow:
    date: str = ""
    hours: dict = field(default_factory=dict)   # {"h1": "P", ...}
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("attendancedate", ""), {k: v for k, v in r.items() if k.startswith("h") and k[1:].isdigit()}, raw=r)

@dataclass
class MarkRow:
    subject_code: str = ""
    subject: str = ""
    subject_id: str = ""
    scored: str = ""
    max_marks: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("subjectcode", ""), r.get("subjectdesc", ""), str(r.get("subjectid", "")),
                   r.get("sumofmarks", ""), r.get("sumofmaxmarks", ""), raw=r)

@dataclass
class ExamResult:
    subject_code: str = ""
    subject: str = ""
    semester: str = ""
    month_year: str = ""
    grade: str = ""
    result: str = ""
    marks: str = ""
    credit: str = ""
    valuation_status: Any = None
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("subjectcode", ""), r.get("subjectdesc", ""), str(r.get("semester", "")),
                   r.get("monthyear", ""), r.get("grade", ""), r.get("result", ""),
                   r.get("marksobtained", ""), str(r.get("credit", "")), r.get("valuationstatus"), raw=r)

@dataclass
class Subject:
    subject_id: str = ""
    code: str = ""
    name: str = ""
    credit: str = ""
    raw: Any = None

    @classmethod
    def from_row(cls, r):
        s = r.get("subjectdetails", "") if isinstance(r, dict) else str(r)
        p = (s.split("##") + [""] * 4)[:4]
        return cls(*p, raw=r)

@dataclass
class GradeRow:
    subject_code: str = ""
    description: str = ""
    category: str = ""
    grade: str = ""
    credit: str = ""
    completed: str = ""
    attempts: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("subjectcode", ""), r.get("description", ""), r.get("subjectcategory", ""),
                   r.get("grade", ""), str(r.get("credit", "")), r.get("completedmonthandyear", ""),
                   r.get("noofattempts", ""), raw=r)

@dataclass
class CreditRow:
    category: str = ""
    required: int = 0
    acquired: int = 0
    semester_id: int = 0
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("subjectcategory", ""), _i(r.get("requiredcredits")), _i(r.get("acquiredcredits")),
                   _i(r.get("semesterid")), raw=r)

@dataclass
class MarkBreakupRow:
    date: str = ""
    component: str = ""
    mark: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_row(cls, r):
        return cls(r.get("markentrydate", ""), r.get("testcomponent", ""), r.get("mark", ""), raw=r)

@dataclass
class Timetable:
    hours: list = field(default_factory=list)      # ["08:30-09:20", ...]
    days: dict = field(default_factory=dict)       # {"Monday": {"08:30-09:20": "21CSC202J", ...}}
    legend: dict = field(default_factory=dict)     # {"21CSC201J": "DATA STRUCTURES ..."}
    raw: dict = field(default_factory=dict)        # {"grid": [...], "legend": [...]}

@dataclass
class Raw:
    """Alpha result: shape not yet known, returns the server payload verbatim."""
    data: Any
    method: int | None = None
    alpha: bool = True
    def __repr__(self): return f"Raw(method={self.method}, {type(self.data).__name__})"
