"""Tests for the semester feedback harvester (mid-sem + end-sem windows).

Run: .venv/bin/python tests/unit/test_feedback.py   (plain script, repo convention)
Fixture HTML is SYNTHETIC — mirrors the live Dec 2026 EndSemFeedback fragment
(questionNo rows 1..12, value-before-id hidden inputs, txtCourseTitle/
txtCourseStaff selects, 6-option rating scale, 'ALREADY REGISTERED' /
'SAVED SUCCESSFULLY' / 'ERROR WHILE SAVING' markers).
Never commit real staff ids harvested from the portal.
"""
import os
import sys
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="fb-test-"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from app.app import _faculty_view  # noqa: E402
from app.http_scraper import (FB_FORMS, _fb_already, _fb_common,  # noqa: E402
                              _fb_question_ids, _fb_saved, _fb_staff_options,
                              _fb_subjects)

FAILS = []
TOTAL = [0]


def check(name, cond, detail=""):
    TOTAL[0] += 1
    if cond:
        print(f"  ok  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name} {detail}")


def _qrows(ids):
    return "".join(f'<input type="hidden" id="questionNo{i}" value="{i}">' * 2 for i in ids)


HIDDEN = """<input type="hidden" value="999001" id="hdnStudentId" />
<input type="hidden" value="2737" id="hdnCourseId"/>
<input type="hidden" value="26" id="hdnAcademicYearId" />
<input type="hidden" value="38172" id="hdnPgsecid" />
<input type="hidden" value="1" id="hdnFeedbackTypeId"/>
<input type="hidden" value="3" id="hdntxtSem" />
<input type="hidden" value="B.Tech.Computer Science and Engineering with specialization in Cloud Computing" id="hdntxtProgramme" />
<input type="hidden" value="Section : A" id="hdntxtSection" />
<input type="hidden" value="44" id="hdnStudentCount" />
<input type="hidden" value="11" id="hdnTotalFeedBack" />
<input type="hidden" value="3" id="previousSemester" />
<input type="hidden" value="" id="hiddenQuestionId"/>"""

SUBJECTS = """<select id="txtCourseTitle" class="form-control w-75" name="txtCourseTitle">
  <option value="90001">DATA STRUCTURES AND ALGORITHMS</option>
  <option value="90002">OPERATING SYSTEMS</option>
  <option value="90003">ADVANCED PROGRAMMING PRACTICE</option>
</select>"""

STAFF = """<select id="txtCourseStaff" class="form-control w-50" name="txtCourseStaff">
  <option value="50001">Dr.Test One-Theory</option>
  <option value="50002">Dr.Test Two-Practical</option>
</select>"""

# LIVE end-sem main fragment: rows render 1..12, hdnFeedbackTypeId=1
END_FRAG = f"""<form id="feedback1" name="feedback1">{HIDDEN}
{SUBJECTS}{STAFF}{_qrows(range(1, 13))}
<input type="hidden" value="0" id="hdnRegisterFeedBack" />
</form>"""

# mid-sem shell: same shape, ids 23..25 in this fixture, feedbacktypeId=2
MID_FRAG = f"""<form id="feedback1" name="feedback1">{HIDDEN}
{SUBJECTS}{STAFF}{_qrows(range(23, 26))}
</form>"""

# SAVED response: success body is a small table; the hidden counter is 1..N
SAVED = """<table class="table" id="home"><tr><td>
    <font color="Green" size="3"> SAVED SUCCESSFULLY </font>
    <input type="hidden" value="1" id="hdnRegisterFeedBack" />
</td></tr></table>"""

ALREADY = ("<div class='alert alert-danger'>ALREADY REGISTERED YOUR FEED BACK  "
           "FOR THIS SUBJECT</div>" + STAFF)
DUPE = '<center> <font color="blue"> ERROR WHILE SAVING! TRY AGAIN </font></center>'

# the live pre-GET for a registered subject is compact: staff select + banner,
# NO question rows and NO subject select
INNER_ALREADY = ALREADY
INNER_OPEN = f"{STAFF}{_qrows(range(1, 13))}<input type=\"hidden\" value=\"0\" id=\"hdnRegisterFeedBack\" />"
NOT_REGISTERED = END_FRAG

print("== FB_FORMS (newest window first) ==")
check("two windows", [f["id"] for f in FB_FORMS] == ["33", "32"], repr(FB_FORMS))
check("window paths", FB_FORMS[0]["page"].endswith("EndSemFeedback.jsp")
      and FB_FORMS[1]["page"].endswith("MidSemFeedback.jsp"), repr(FB_FORMS))
check("inner paths differ", FB_FORMS[0]["inner"].endswith("StudentFeedBackInnerForm.jsp")
      and FB_FORMS[1]["inner"].endswith("MidSemFeedbackInner.jsp"), repr(FB_FORMS))

print("== _fb_common (value-before-id attribute order) ==")
c = _fb_common(END_FRAG)
check("studenId", c["studenId"] == "999001", repr(c["studenId"]))
check("programme", c["programme"].startswith("B.Tech.Computer"), repr(c["programme"]))
check("section", c["section"] == "Section : A", repr(c["section"]))
check("classstrenth", c["classstrenth"] == "44", repr(c["classstrenth"]))
check("academicyearid", c["academicyearid"] == "26", repr(c["academicyearid"]))
check("courseid", c["courseid"] == "2737", repr(c["courseid"]))
check("hdnPgsecid", c["hdnPgsecid"] == "38172", repr(c["hdnPgsecid"]))
check("semesterId", c["semesterId"] == "3", repr(c["semesterId"]))
check("totalFeedBack", c["totalFeedBack"] == "11", repr(c["totalFeedBack"]))
check("feedbacktypeId", c["feedbacktypeId"] == "1", repr(c["feedbacktypeId"]))
check("previousSemester", c["previousSemester"] == "3", repr(c["previousSemester"]))

print("== _fb_subjects ==")
subs = _fb_subjects(END_FRAG)
check("3 subjects", len(subs) == 3, repr(subs))
check("ids+names", subs[0] == ("90001", "DATA STRUCTURES AND ALGORITHMS"), repr(subs[0]))

print("== _fb_staff_options ==")
staff = _fb_staff_options(END_FRAG)
check("2 staff", len(staff) == 2, repr(staff))
check("id+name-kind", staff[0] == ("50001", "Dr.Test One-Theory"), repr(staff[0]))
check("ALREADY fragment still lists staff (never skip a teacher off it)",
      _fb_staff_options(INNER_ALREADY) == staff, repr(_fb_staff_options(INNER_ALREADY)))

print("== done signals ==")
check("SAVED SUCCESSFULLY", _fb_saved(SAVED) is True)
check("open form is not saved", _fb_saved(INNER_OPEN) is False)
check("ALREADY banner", _fb_already(INNER_ALREADY) is True)
check("dedupe marker is not 'already'", _fb_already(DUPE) is False)
# regression (2026-12-03): hdnRegisterFeedBack is a running COUNT of registered
# subjects, not a per-teacher done flag — after the first submit every later
# pre-GET carried 1 and the old code skipped every remaining teacher.
check("flag alone is NOT a done signal",
      _fb_already('<input type="hidden" value="1" id="hdnRegisterFeedBack" />') is False)
check("saved body is not 'already'", _fb_already(SAVED) is False)

print("== _fb_question_ids (rendered rows, not a hardcoded set) ==")
check("end-sem rows 1..12", _fb_question_ids(END_FRAG) == ",".join(str(i) for i in range(1, 13)) + ",",
      repr(_fb_question_ids(END_FRAG)))
check("mid-sem ids pass through", _fb_question_ids(MID_FRAG) == "23,24,25,",
      repr(_fb_question_ids(MID_FRAG)))
check("hidden field fallback", _fb_question_ids(
    '<input type="hidden" name="hiddenQuestionId" value="30,31," />') == "30,31,")
check("empty hidden field -> None", _fb_question_ids(
    '<input type="hidden" value="" id="hiddenQuestionId"/>') is None)
check("no rows -> None (caller refuses, never guesses)", _fb_question_ids("<div>x</div>") is None)

print("== _faculty_view ==")
fmap = {
    "DATA STRUCTURES AND ALGORITHMS": {"subject_id": "90001",
                                       "staff": [["50001", "Dr.Priyanka  Gupta-Theory"],
                                                 ["50002", "Dr. Dinesh  Kumar-Theory"]]},
    "PROFESSIONAL ETHICS": {"subject_id": "90002",
                            "staff": [["50003", "Dr.Niharika  Shukla-Theory"]]},
    "SOME UNLISTED SUBJECT": {"subject_id": "90003", "staff": [["0", "Unknown"]]},
}
courses = [{"code": "21CSC201J", "name": "DATA STRUCTURES AND ALGORITHMS", "credits": 4},
           {"code": "21LEM201T", "name": "PROFESSIONAL ETHICS", "credits": 0}]
fv = _faculty_view(fmap, courses)
check("2 rows (Unknown staff hidden)", len(fv) == 2, repr(fv))
check("sorted by name", [r["name"] for r in fv] == ["Data Structures And Algorithms", "Professional Ethics"])
check("code joined", fv[0]["code"] == "21CSC201J" and fv[1]["code"] == "21LEM201T", repr(fv))
check("staff title-cased", fv[0]["staff"][0][1] == "Dr.Priyanka Gupta", repr(fv[0]["staff"]))
check("kind split", fv[0]["staff"][0][2] == "Theory", repr(fv[0]["staff"]))
fv2 = _faculty_view({}, [{"code": "21CSC201J", "description": "DATA STRUCTURES AND ALGORITHMS",
                          "absent": 2, "attended": 30, "max_hours": 40}])
check("prod course shape (description) — no KeyError, empty map -> []", fv2 == [], repr(fv2))
fv3 = _faculty_view({"Data Structures And Algorithms": {"staff": [["9", "Dr. X-Theory"]]}},
                    [{"code": "21CSC201J", "description": "DATA STRUCTURES AND ALGORITHMS"}])
check("prod course shape joins code via description", fv3 and fv3[0]["code"] == "21CSC201J", repr(fv3))
check("empty map -> []", _faculty_view({}, courses) == [])
check("empty courses -> blank codes", _faculty_view(fmap, [])[0]["code"] == "")
courses_ws = [{"code": "21CSC201J", "name": "DATA  STRUCTURES AND ALGORITHMS ", "credits": 4}]
check("whitespace-normalised join", _faculty_view(fmap, courses_ws)[0]["code"] == "21CSC201J")

print("== _fb_plan (preview == submission payload) ==")
from app.app import _fb_plan  # noqa: E402

plan = _fb_plan(fmap)
check("plan skips unknown-only subject", len(plan) == 3, repr(plan))
check("plan fields", set(plan[0].keys()) == {"subject", "teacher", "name", "kind", "staff_id", "comment", "qids"}, repr(plan[0]))
check("teacher name+kind", plan[0]["teacher"] == "Dr.Priyanka Gupta (Theory)", repr(plan[0]))
check("staff_id carried", plan[0]["staff_id"] == "50001", repr(plan[0]))
check("BOTH DSA teachers planned",
      [p["staff_id"] for p in plan if p["subject"] == "Data Structures And Algorithms"] == ["50001", "50002"],
      repr([p for p in plan if "Data" in p["subject"]]))
check("comment literal 'none'", plan[0]["comment"] == "none", repr(plan[0]["comment"]))
check("comment <= 250", all(len(p["comment"]) <= 250 for p in plan))
check("empty map -> empty plan", _fb_plan({}) == [])
check("unknown-only -> empty plan",
      _fb_plan({"SOME UNLISTED SUBJECT": {"subject_id": "90003", "staff": [["0", "Unknown"]]}}) == [])

print("== migration (fresh DB) ==")
import sqlite3

db_path = os.path.join(os.environ["DATA_DIR"], "srm.db")
conn = sqlite3.connect(db_path)
cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
conn.close()
check("faculty_map_json column", "faculty_map_json" in cols, str(cols))
check("fb_open column (v16, feedback window availability)", "fb_open" in cols, str(cols))

print("== fill endpoint guards (test client, no server) ==")
import app.app as AA

client = AA.app.test_client()
r = client.post("/api/feedback/fill")
check("unauthenticated -> 302 to /login",
      r.status_code == 302 and "/login" in (r.headers.get("Location") or ""),
      f"status={r.status_code} loc={r.headers.get('Location')}")
tok = AA.make_session_token("zz9999")
client.set_cookie("srm_session", tok)
r2 = client.post("/api/feedback/fill")
j = r2.get_json() or {}
check("no feedback data -> 400", r2.status_code == 400 and not j.get("ok"),
      f"status={r2.status_code} body={j}")

print("== fill endpoint response body (CWE-209) ==")
import json as _json
import time as _time
from app import http_scraper as HS
from app.http_scraper import HttpScraperError

SEC_NETID = "zz9998"
c = AA.db()
c.execute("INSERT OR REPLACE INTO users(netid, password, faculty_map_json) VALUES(?, 'unused-by-tests', ?)",
          (SEC_NETID, _json.dumps({"DATA STRUCTURES AND ALGORITHMS":
                                   {"subject_id": "90001",
                                    "staff": [["50001", "Dr.Test One-Theory"]]}})))
c.execute("INSERT OR REPLACE INTO portal_sessions(netid, cookies_json, created) VALUES(?, ?, ?)",
          (SEC_NETID, _json.dumps([{"name": "JSESSIONID", "value": "synthetic"}]), int(_time.time())))
c.commit(); c.close()
client2 = AA.app.test_client()
client2.set_cookie("srm_session", AA.make_session_token(SEC_NETID))

_orig_fill = HS.fill_feedback


def _raise(*a, **k):
    raise HttpScraperError("secret-internal-detail-XYZ")


HS.fill_feedback = _raise
r3 = client2.post("/api/feedback/fill")
body3 = r3.get_data(as_text=True)
check("exception text never echoed (CWE-209)",
      r3.status_code == 502 and "secret-internal-detail-XYZ" not in body3
      and "feedback submission failed" in body3,
      f"status={r3.status_code} body={body3[:200]}")

HS.fill_feedback = lambda *a, **k: {"error": "portal session expired — sync first"}
r4 = client2.post("/api/feedback/fill")
j4 = r4.get_json() or {}
check("portal-state refusal keeps its own literal",
      r4.status_code == 502 and j4.get("error") == "portal session expired — sync first",
      f"status={r4.status_code} body={j4}")
HS.fill_feedback = _orig_fill

print("== feedback window availability (fb_open) ==")
_orig_page, _orig_harvest = HS._fb_page, HS._fb_harvest


def _page_from(frag_by_id):
    def _f(opener, base, xheaders, spec):
        v = frag_by_id.get(spec["id"])
        if isinstance(v, Exception):
            raise v
        return v
    return _f


def _raise_exc(exc):
    def _f(*a, **k):
        raise exc
    return _f


def _mk_map():
    return {"SOME SUBJECT": {"subject_id": "1", "staff": [["5", "Dr. X-Theory"]]}}


HS._fb_harvest = lambda *a, **k: _mk_map()
check("_fb_cold: real map -> (map, 1)", HS._fb_cold(None, "", {}, "n") == (_mk_map(), 1))
HS._fb_harvest = _raise_exc(HS.FeedbackWindowClosed("closed"))
check("_fb_cold: window closed -> (None, 0)", HS._fb_cold(None, "", {}, "n") == (None, 0))
HS._fb_harvest = _raise_exc(HS.HttpScraperError("markup"))
check("_fb_cold: other harvest failure -> (None, None) preserve stored",
      HS._fb_cold(None, "", {}, "n") == (None, None))
HS._fb_harvest = _raise_exc(ValueError("boom"))
check("_fb_cold: crash -> (None, None), sync still ships", HS._fb_cold(None, "", {}, "n") == (None, None))
HS._fb_harvest = _orig_harvest

print("== _fb_scan: both windows, newest first ==")
HS._fb_page = _page_from({"33": END_FRAG, "32": MID_FRAG})
state, spec, frag = HS._fb_scan(None, "https://x.invalid", {})
check("end-sem open wins", state == "open" and spec["id"] == "33" and frag is END_FRAG,
      f"{state} {spec and spec['id']}")
CLOSED_SHELL = ('<form id="feedback1"><input id="txtCourseTitle" value="">'
                '<div class="alert alert-info"> Service period deactivated </div></form>')
HS._fb_page = _page_from({"33": CLOSED_SHELL, "32": MID_FRAG})
state, spec, _f = HS._fb_scan(None, "https://x.invalid", {})
check("mid-sem still found when end-sem is shut", state == "open" and spec["id"] == "32",
      f"{state} {spec and spec['id']}")
HS._fb_page = _page_from({"33": CLOSED_SHELL, "32": CLOSED_SHELL})
check("both shut -> closed", HS._fb_scan(None, "https://x.invalid", {})[0] == "closed")
HS._fb_page = _page_from({"33": "<html>youLogin bounced</html>", "32": CLOSED_SHELL})
check("dead window + shut other -> unknown (preserve)", HS._fb_scan(None, "https://x.invalid", {})[0] == "unknown")
HS._fb_page = _page_from({"33": HttpScraperError("reset"), "32": CLOSED_SHELL})
check("transport fail + shut other -> unknown", HS._fb_scan(None, "https://x.invalid", {})[0] == "unknown")

print("== _fb_harvest: end-sem inner contract ==")
_calls = []


def _harvest_post(opener, base, xheaders, query, spec):
    _calls.append((spec["inner"], query))
    return "u", f"{STAFF}{_qrows(range(1, 13))}"


HS._fb_page = _page_from({"33": END_FRAG, "32": CLOSED_SHELL})
_orig_post = HS._fb_post
HS._fb_post = _harvest_post
m = HS._fb_harvest(None, "https://x.invalid", {}, "n")
check("3 subjects harvested", len(m) == 3, repr(m))
check("end-sem inner endpoint used",
      all(inner.endswith("StudentFeedBackInnerForm.jsp") for inner, _q in _calls), repr(_calls[:1]))
check("staff captured", m["DATA STRUCTURES AND ALGORITHMS"]["staff"] ==
      [["50001", "Dr.Test One-Theory"], ["50002", "Dr.Test Two-Practical"]], repr(m))
HS._fb_post = _orig_post

print("== fill_feedback: EVERY pending teacher is submitted ==")
# The 2026 mid-sem bug: the subject-level view goes compact + 'ALREADY
# REGISTERED' as soon as ONE teacher of that subject is saved, and the old
# code skipped every remaining teacher. The per-TEACHER fetch (functionId=2)
# is the precise signal: a pending teacher answers with the full form even
# when a colleague is already done (verified live 2026-12-03).
HS._fb_page = _page_from({"33": END_FRAG, "32": CLOSED_SHELL})
_seq = []


def _fill_post(opener, base, xheaders, query, spec):
    import urllib.parse
    q = urllib.parse.parse_qs(query.lstrip("&"))
    forwhat = q.get("forWhat", [""])[0]
    staffid = q.get("staffid", [""])[0]
    _seq.append((forwhat, staffid, query))
    if forwhat == "1":
        return "u", INNER_OPEN          # both teachers pending -> full form
    return "u", SAVED


_orig_req = HS._req


def _fill_req(opener, url, headers, data=None, **kw):
    return "https://x/students/template/HRDSystem.jsp", b"HRDSystem"


HS._fb_post = _fill_post
HS._req = _fill_req
test_plan = [{"subject": "Data Structures And Algorithms", "teacher": "Dr.Test One (Theory)",
              "staff_id": "50001", "comment": "none", "qids": ""},
             {"subject": "Data Structures And Algorithms", "teacher": "Dr.Test Two (Practical)",
              "staff_id": "50002", "comment": "none", "qids": ""}]
res = HS.fill_feedback("n", test_plan, _json.dumps([{"name": "JSESSIONID", "value": "x"}]))
check("first teacher filled",
      "Data Structures And Algorithms · Dr.Test One (Theory)" in res["filled"], repr(res))
check("BOTH pending teachers filled", len(res["filled"]) == 2, repr(res))
check("nothing skipped as already", res["already"] == [], repr(res))
check("no failures", res["failed"] == [], repr(res))
subs = [q for (fw, sid, q) in _seq if fw == "2"]
preg = [q for (fw, sid, q) in _seq if fw == "1"]
check("per-teacher pre-GET (functionId=2 + staffid)",
      len(preg) == 2 and all("functionId=2" in q and "staffid=5000" in q for q in preg), repr(preg[:1]))
check("submit answered 12 questions with 5s",
      "hiddenQuestionId=1%2C2%2C3%2C4%2C5%2C6%2C7%2C8%2C9%2C10%2C11%2C12%2C" in subs[0]
      and "hiddenAnswerId=5%2C5%2C5%2C5%2C5%2C5%2C5%2C5%2C5%2C5%2C5%2C5%2C" in subs[0],
      subs[0][:300])
check("end-sem submit never sends feedbacktypeId", "feedbacktypeId" not in subs[0], subs[0][:300])
check("practical teacher gets subjectTypeId=3", "subjectTypeId=3" in subs[1], subs[1][:300])

print("== fill_feedback: a done teacher is reported via the submit verdict ==")
HS._fb_post = lambda o, b, x, q, s: (
    ("u", INNER_ALREADY) if "forWhat=1" in q else ("u", DUPE))
res_d = HS.fill_feedback("n", test_plan[:1], _json.dumps([{"name": "JSESSIONID", "value": "x"}]))
check("done teacher -> already (ERROR + banner)", res_d["already"] == ["Data Structures And Algorithms · Dr.Test One (Theory)"],
      repr(res_d))
check("done teacher is not filled/failed", res_d["filled"] == [] and res_d["failed"] == [], repr(res_d))
# fully-compact + no ids anywhere: skip the pointless submit, report already
HS._fb_page = _page_from({"33": END_FRAG.replace(_qrows(range(1, 13)), ""), "32": CLOSED_SHELL})
res_n = HS.fill_feedback("n", [{"subject": "Data Structures And Algorithms",
                                "teacher": "Dr.Test One (Theory)", "staff_id": "50001",
                                "comment": "none", "qids": ""}],
                         _json.dumps([{"name": "JSESSIONID", "value": "x"}]))
check("no ids at all -> already without submit", res_n["already"] == ["Data Structures And Algorithms · Dr.Test One (Theory)"],
      repr(res_n))
HS._fb_page = _page_from({"33": END_FRAG, "32": CLOSED_SHELL})

print("== fill_feedback: subject banner + rows must NOT skip a pending teacher ==")
_seq.clear()
BANNER_WITH_ROWS = INNER_ALREADY + _qrows(range(1, 13))
HS._fb_post = lambda o, b, x, q, s: ("u", BANNER_WITH_ROWS) if "forWhat=1" in q else ("u", SAVED)
res_b = HS.fill_feedback("n", test_plan[:1], _json.dumps([{"name": "JSESSIONID", "value": "x"}]))
check("banner with rows still submits", res_b["filled"] == ["Data Structures And Algorithms · Dr.Test One (Theory)"],
      repr(res_b))

print("== fill_feedback: fully-compact pages fall back to stored qids ==")
# Live 2026-12-03: after the first save the main page ALSO goes compact (no
# question rows), so a late teacher has no live id source anywhere. The
# harvest stores the window-global ids on every subject; the plan carries
# them; the fill must use them instead of refusing.
COMPACT_MAIN = END_FRAG.replace(_qrows(range(1, 13)), "")
HS._fb_page = _page_from({"33": COMPACT_MAIN, "32": CLOSED_SHELL})
_seq.clear()


def _compact_post(o, b, x, q, sp):
    _seq.append(("2" if "forWhat=2" in q else "1", "", q))
    return ("u", STAFF) if "forWhat=1" in q else ("u", SAVED)


HS._fb_post = _compact_post
_res_c = HS.fill_feedback("n", [{"subject": "Data Structures And Algorithms",
                                 "teacher": "Dr.Test One (Theory)", "staff_id": "50001",
                                 "comment": "none", "qids": "1,2,3,",}],
                          _json.dumps([{"name": "JSESSIONID", "value": "x"}]))
check("compact inner + compact main still fills via plan qids", _res_c["filled"] and not _res_c["failed"],
      repr(_res_c))
_last = [q for (fw, sid, q) in _seq if fw == "2"][-1]
check("stored qids used verbatim", "hiddenQuestionId=1%2C2%2C3%2C" in _last
      and "hiddenAnswerId=5%2C5%2C5%2C" in _last, _last[:240])

print("== _fb_harvest stores window-global qids ==")
HS._fb_page = _page_from({"33": END_FRAG, "32": CLOSED_SHELL})
HS._fb_post = _harvest_post
m3 = HS._fb_harvest(None, "https://x.invalid", {}, "n")
check("qids stored on every subject",
      all(v.get("qids") == ",".join(str(i) for i in range(1, 13)) + "," for v in m3.values()),
      repr({k: v.get("qids") for k, v in m3.items()}))
HS._fb_post = _orig_post

print("== fill_feedback: both windows shut -> closed=True ==")
HS._fb_page = _page_from({"33": CLOSED_SHELL, "32": CLOSED_SHELL})
res3 = HS.fill_feedback("n", test_plan[:1], _json.dumps([{"name": "JSESSIONID", "value": "x"}]))
check("closed flag set", res3.get("closed") is True and "closed on the portal" in res3.get("error", ""),
      repr(res3))

print("== _fb_frag_state: live closed-window captures ==")
_LIVE_CLOSED = ('<form id="feedback1"><input id="txtCourseTitle" value="">'
                '<div class="alert alert-info"> Service period deactivated </div>'
                '<script>var studentTotalFeedBackCount="";</script></form>')
check("live 2026-10-20 fragment -> closed", HS._fb_frag_state(_LIVE_CLOSED) == "closed",
      repr(HS._fb_frag_state(_LIVE_CLOSED)))
check("live wording case-insensitive",
      HS._fb_frag_state(_LIVE_CLOSED.replace("Service period deactivated",
                                             "SERVICE PERIOD DEACTIVATED")) == "closed")
check("drifted wording: shell + zero subjects -> closed",
      HS._fb_frag_state('<form id="feedback1"><input id="txtCourseTitle" value="">'
                        "<div>The form window is no longer active</div></form>") == "closed")
check("old 'Service closed' wording still closed",
      HS._fb_frag_state('<div class="alert alert-info"> Service closed </div>') == "closed")
check("open form -> open", HS._fb_frag_state(END_FRAG) == "open", "END_FRAG has subjects, must be open")
check("login bounce -> dead", HS._fb_frag_state("<html>youLogin bounced</html>") == "dead")
check("no shell -> broken", HS._fb_frag_state("<div>something else entirely</div>") == "broken")

print("== _fb_probe: hot-sync availability ==")
HS._fb_page = _page_from({"33": CLOSED_SHELL, "32": CLOSED_SHELL})
check("probe: both shut -> 0", HS._fb_probe(None, "https://x.invalid", {}, "n") == 0)
HS._fb_page = _page_from({"33": END_FRAG, "32": CLOSED_SHELL})
check("probe: end-sem open -> 1", HS._fb_probe(None, "https://x.invalid", {}, "n") == 1)
HS._fb_page = _page_from({"33": CLOSED_SHELL, "32": MID_FRAG})
check("probe: mid-sem open -> 1", HS._fb_probe(None, "https://x.invalid", {}, "n") == 1)
HS._fb_page = _raise_exc(HttpScraperError("reset"))
check("probe: transport failure -> None (preserve stored)",
      HS._fb_probe(None, "https://x.invalid", {}, "n") is None)
HS._fb_page = _orig_page
HS._fb_post = _orig_post
HS.fill_feedback = _orig_fill

print("== _merge_fetch_result fb_open preserve contract ==")
from app.app import _merge_fetch_result  # noqa: E402

_ex = {"personal_details_json": "{}", "subjects_json": "{}", "marks_json": "[]",
       "exam_schedule_json": "[]", "faculty_map_json": "{}", "fb_open": 0}
check("res carries fb_open -> written (learned open)", _merge_fetch_result(_ex, {"fb_open": 1})[5] == 1)
check("res carries fb_open=0 -> written (Service closed)",
      _merge_fetch_result(dict(_ex, fb_open=1), {"fb_open": 0})[5] == 0)
check("hot sync (key absent) -> stored 0 preserved (stays archived)", _merge_fetch_result(_ex, {})[5] == 0)
check("unknown failure (key absent, stored 1) -> preserved open",
      _merge_fetch_result(dict(_ex, fb_open=1), {})[5] == 1)
check("first fetch (no row) -> optimistic 1 (column DEFAULT)", _merge_fetch_result(None, {})[5] == 1)
_ex2 = dict(_ex); del _ex2["fb_open"]
check("pre-v16 row without the column -> 1, never KeyError", _merge_fetch_result(_ex2, {})[5] == 1)

print("== fill endpoint + render gate on fb_open ==")
_CLOSED_NETID = "zz9996"
c = AA.db()
c.execute("""INSERT OR REPLACE INTO users(netid, password, faculty_map_json, fb_open)
             VALUES(?, 'unused-by-tests', ?, 0)""",
          (_CLOSED_NETID,
           _json.dumps({"DATA STRUCTURES AND ALGORITHMS":
                        {"subject_id": "90001", "staff": [["50001", "Dr.Test One-Theory"]]}})))
c.commit(); c.close()


def _boom(*a, **k):
    raise AssertionError("portal contacted while the window is closed")


HS.fill_feedback = _boom
closed_cli = AA.app.test_client()
closed_cli.set_cookie("srm_session", AA.make_session_token(_CLOSED_NETID))
rc = closed_cli.post("/api/feedback/fill")
jc = rc.get_json() or {}
check("fb_open=0 -> 409, no portal contact",
      rc.status_code == 409 and not jc.get("ok") and "closed on the portal" in jc.get("error", ""),
      f"status={rc.status_code} body={jc}")
HS.fill_feedback = _orig_fill

_RENDER_NETID = "zz9995"
c = AA.db()
c.execute("""INSERT OR REPLACE INTO users(netid, password, faculty_map_json, fb_open)
             VALUES(?, 'unused-by-tests', ?, 0)""",
          (_RENDER_NETID,
           _json.dumps({"DATA STRUCTURES AND ALGORITHMS":
                        {"subject_id": "90001", "staff": [["50001", "Dr.Test One-Theory"]]}})))
c.commit(); c.close()
rc_cli = AA.app.test_client()
rc_cli.set_cookie("srm_session", AA.make_session_token(_RENDER_NETID))
h0 = rc_cli.get("/").get_data(as_text=True)
check("render fb_open=0: no #fb-cta", "fb-cta" not in h0)
check("render fb_open=0: no #fb-modal", "fb-modal" not in h0)
check("render fb_open=0: Teachers list still rendered",
      "Teachers" in h0 and "Dr. Test One" in h0)
c = AA.db(); c.execute("UPDATE users SET fb_open=1 WHERE netid=?", (_RENDER_NETID,)); c.commit(); c.close()
h1 = rc_cli.get("/").get_data(as_text=True)
check("render fb_open=1 (auto-unarchive): CTA + modal back", "fb-cta" in h1 and "fb-modal" in h1)
check("CTA text is semester-neutral", "Auto-fill semester feedback" in h1, h1[:0])

print("== fill refusal: portal-confirmed closed self-heals fb_open ==")
HS.fill_feedback = lambda *a, **k: {
    "error": "the semester feedback window is closed on the portal — nothing submitted",
    "closed": True}
_SELFHEAL_NETID = "zz9994"
c = AA.db()
c.execute("""INSERT OR REPLACE INTO users(netid, password, faculty_map_json, fb_open)
             VALUES(?, 'unused-by-tests', ?, 1)""",
          (_SELFHEAL_NETID,
           _json.dumps({"DATA STRUCTURES AND ALGORITHMS":
                        {"subject_id": "90001", "staff": [["50001", "Dr.Test One-Theory"]]}})))
c.execute("INSERT OR REPLACE INTO portal_sessions(netid, cookies_json, created) VALUES(?, ?, ?)",
          (_SELFHEAL_NETID, _json.dumps([{"name": "JSESSIONID", "value": "synthetic"}]), int(_time.time())))
c.commit(); c.close()
sh_cli = AA.app.test_client()
sh_cli.set_cookie("srm_session", AA.make_session_token(_SELFHEAL_NETID))
rsh = sh_cli.post("/api/feedback/fill")
jsh = rsh.get_json() or {}
check("portal-confirmed closed -> 409 + closed flag",
      rsh.status_code == 409 and not jsh.get("ok") and jsh.get("closed") is True
      and "closed on the portal" in jsh.get("error", ""),
      f"status={rsh.status_code} body={jsh}")
c = AA.db()
row = c.execute("SELECT fb_open FROM users WHERE netid=?", (_SELFHEAL_NETID,)).fetchone()
c.close()
check("self-heal: fb_open flipped 1->0 (CTA archived)", row and row[0] == 0, repr(row))
HS.fill_feedback = _orig_fill

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed" if not FAILS else f"\nFAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
