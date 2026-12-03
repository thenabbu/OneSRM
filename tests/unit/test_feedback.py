"""Mid-sem feedback harvester + faculty map.

Fixture HTML is SYNTHETIC — mirrors the live Oct 2026 MidSemFeedback structure
(value-before-id hidden inputs, txtCourseTitle/txtCourseStaff selects, 6-option
rating scale, 'ALREADY REGISTERED' / 'SAVED SUCCESSFULLY' markers). Never commit
real staff ids harvested from the portal.
"""
import json
import time

import pytest

FRAG = """<form id="feedback1" name="feedback1">
<input type="hidden" value="999001" id="hdnStudentId" />
<input type="hidden" value="2737" id="hdnCourseId"/>
<input type="hidden" value="26" id="hdnAcademicYearId" />
<input type="hidden" value="38172" id="hdnPgsecid" />
<input type="hidden" value="2" id="hdnFeedbackTypeId"/>
<input type="hidden" value="3" id="hdntxtSem" />
<input type="hidden" value="B.Tech.Computer Science and Engineering with specialization in Cloud Computing" id="hdntxtProgramme" />
<input type="hidden" value="Section : A" id="hdntxtSection" />
<input type="hidden" value="44" id="hdnStudentCount" />
<input type="hidden" value="12" id="hdnTotalFeedBack" />
<input type="hidden" value="3" id="previousSemester" />
<select id="txtCourseTitle" class="form-control w-75" name="txtCourseTitle">
  <option value="90001">DATA STRUCTURES AND ALGORITHMS</option>
  <option value="90002">OPERATING SYSTEMS</option>
  <option value="90003">ADVANCED PROGRAMMING PRACTICE</option>
</select>
<select id="txtCourseStaff" class="form-control w-50" name="txtCourseStaff">
  <option value="50001">Dr.Test One-Theory</option>
  <option value="50002">Dr.Test Two-Theory</option>
</select>
</form>"""

SAVED = """<table class="table" id="home"><tr><td>
    <font color="Green" size="3"> SAVED SUCCESSFULLY </font>
    <input type="hidden" value="1" id="hdnRegisterFeedBack" />
</td></tr></table>"""

ALREADY = "<div class='alert alert-danger'>ALREADY REGISTERED YOUR FEED BACK  FOR THIS SUBJECT</div>"
NOT_REGISTERED = FRAG

FMAP = {
    "DATA STRUCTURES AND ALGORITHMS": {"subject_id": "90001",
                                       "staff": [["50001", "Dr.Priyanka  Gupta-Theory"],
                                                 ["50002", "Dr. Dinesh  Kumar-Theory"]]},
    "PROFESSIONAL ETHICS": {"subject_id": "90002",
                            "staff": [["50003", "Dr.Niharika  Shukla-Theory"]]},
    "SOME UNLISTED SUBJECT": {"subject_id": "90003", "staff": [["0", "Unknown"]]},
}
COURSES = [{"code": "21CSC201J", "name": "DATA STRUCTURES AND ALGORITHMS", "credits": 4},
           {"code": "21LEM201T", "name": "PROFESSIONAL ETHICS", "credits": 0}]

LIVE_CLOSED = ('<form id="feedback1"><input id="txtCourseTitle" value="">'
               '<div class="alert alert-info"> Service period deactivated </div>'
               '<script>var studentTotalFeedBackCount="";</script></form>')


def _hs():
    from app import http_scraper
    return http_scraper


def _app():
    from app import app as A
    return A


@pytest.mark.parametrize("key,expected", [
    ("studenId", "999001"),
    ("programme", "B.Tech.Computer"),
    ("section", "Section : A"),
    ("classstrenth", "44"),
    ("academicyearid", "26"),
    ("courseid", "2737"),
    ("hdnPgsecid", "38172"),
    ("semesterId", "3"),
    ("totalFeedBack", "12"),
    ("feedbacktypeId", "2"),
    ("previousSemester", "3"),
], ids=["studenId", "programme", "section", "classstrenth", "academicyearid",
        "courseid", "hdnPgsecid", "semesterId", "totalFeedBack", "feedbacktypeId",
        "previousSemester"])
def test_fb_common_value_before_id(app, key, expected):
    common = _hs()._fb_common(FRAG)
    if key == "programme":
        assert common[key].startswith(expected), repr(common[key])
    else:
        assert common[key] == expected, repr(common[key])


def test_fb_subjects_count(app):
    assert len(_hs()._fb_subjects(FRAG)) == 3


def test_fb_subjects_ids_and_names(app):
    assert _hs()._fb_subjects(FRAG)[0] == ("90001", "DATA STRUCTURES AND ALGORITHMS")


def test_fb_staff_count(app):
    assert len(_hs()._fb_staff_options(FRAG)) == 2


def test_fb_staff_id_and_name_kind(app):
    assert _hs()._fb_staff_options(FRAG)[0] == ("50001", "Dr.Test One-Theory")


@pytest.mark.parametrize("html,expected", [
    (ALREADY, True),
    (SAVED, True),
    ('<input type="hidden" id="hdnRegisterFeedBack" value="1" />', True),
    ('<input type="hidden" id="hdnRegisterFeedBack" value="0" />', False),
    (NOT_REGISTERED, False),
], ids=["already-registered", "saved-value-before-id", "id-first-value-1",
        "value-0", "open-form"])
def test_fb_registered(app, html, expected):
    assert _hs()._fb_registered(html) is expected


@pytest.mark.parametrize("html,expected", [
    ('<input type="hidden" name="hiddenQuestionId" value="23,24,25," />', "23,24,25,"),
    ('<input type="hidden" value="30,31," name="hiddenQuestionId" />', "30,31,"),
    ("<div>no hidden fields</div>", None),
], ids=["live-ids", "value-before-name", "absent-fallback"])
def test_fb_question_ids(app, html, expected):
    assert _hs()._fb_question_ids(html) == expected


def test_default_question_set_covers_14(app):
    assert len([x for x in _hs().DEFAULT_FB_QIDS.split(",") if x.strip()]) == 14


def test_faculty_view_two_rows_unknown_hidden(app):
    assert len(_app()._faculty_view(FMAP, COURSES)) == 2


def test_faculty_view_sorted_by_name(app):
    rows = _app()._faculty_view(FMAP, COURSES)
    assert [r["name"] for r in rows] == ["Data Structures And Algorithms", "Professional Ethics"]


def test_faculty_view_code_joined(app):
    rows = _app()._faculty_view(FMAP, COURSES)
    assert rows[0]["code"] == "21CSC201J" and rows[1]["code"] == "21LEM201T", repr(rows)


def test_faculty_view_staff_title_cased(app):
    rows = _app()._faculty_view(FMAP, COURSES)
    assert rows[0]["staff"][0][1] == "Dr.Priyanka Gupta", repr(rows[0]["staff"])


def test_faculty_view_kind_split(app):
    rows = _app()._faculty_view(FMAP, COURSES)
    assert rows[0]["staff"][0][2] == "Theory", repr(rows[0]["staff"])


def test_faculty_view_prod_description_shape_empty_map(app):
    rows = _app()._faculty_view(
        {}, [{"code": "21CSC201J", "description": "DATA STRUCTURES AND ALGORITHMS",
              "absent": 2, "attended": 30, "max_hours": 40}])
    assert rows == [], repr(rows)


def test_faculty_view_prod_description_joins_code(app):
    rows = _app()._faculty_view(
        {"Data Structures And Algorithms": {"staff": [["9", "Dr. X-Theory"]]}},
        [{"code": "21CSC201J", "description": "DATA STRUCTURES AND ALGORITHMS"}])
    assert rows and rows[0]["code"] == "21CSC201J", repr(rows)


def test_faculty_view_empty_map(app):
    assert _app()._faculty_view({}, COURSES) == []


def test_faculty_view_empty_courses_blank_codes(app):
    assert _app()._faculty_view(FMAP, [])[0]["code"] == ""


def test_faculty_view_whitespace_normalised_join(app):
    courses = [{"code": "21CSC201J", "name": "DATA  STRUCTURES AND ALGORITHMS ", "credits": 4}]
    assert _app()._faculty_view(FMAP, courses)[0]["code"] == "21CSC201J"


def test_comment_literal_none(app):
    assert _app()._fb_plan(FMAP)[0]["comment"] == "none"


def test_fb_plan_skips_unknown_only_subject(app):
    plan = _app()._fb_plan(FMAP)
    assert len(plan) == 3, repr(plan)


def test_fb_plan_fields(app):
    plan = _app()._fb_plan(FMAP)
    assert set(plan[0].keys()) == {"subject", "teacher", "staff_id", "comment"}, repr(plan[0])


def test_fb_plan_teacher_name_and_kind(app):
    assert _app()._fb_plan(FMAP)[0]["teacher"] == "Dr.Priyanka Gupta (Theory)"


def test_fb_plan_staff_id_carried(app):
    assert _app()._fb_plan(FMAP)[0]["staff_id"] == "50001"


def test_fb_plan_both_dsa_teachers(app):
    plan = _app()._fb_plan(FMAP)
    assert [p["staff_id"] for p in plan
            if p["subject"] == "Data Structures And Algorithms"] == ["50001", "50002"], \
        repr([p for p in plan if "Data" in p["subject"]])


def test_fb_plan_second_teacher_label(app):
    assert _app()._fb_plan(FMAP)[1]["teacher"] == "Dr. Dinesh Kumar (Theory)"


def test_fb_plan_comment_literal(app):
    assert _app()._fb_plan(FMAP)[0]["comment"] == "none"


def test_fb_plan_comment_within_250(app):
    assert all(len(p["comment"]) <= 250 for p in _app()._fb_plan(FMAP))


def test_fb_plan_no_kind_teacher_label(app):
    plan = _app()._fb_plan({"X": {"subject_id": "9", "staff": [["5", "Dr. X"]]}})
    assert plan[0]["teacher"] == "Dr. X", repr(plan)


def test_fb_plan_empty_map(app):
    assert _app()._fb_plan({}) == []


def test_fb_plan_unknown_only(app):
    assert _app()._fb_plan(
        {"SOME UNLISTED SUBJECT": {"subject_id": "90003", "staff": [["0", "Unknown"]]}}) == []


def test_fb_plan_rows_equal_staff_count(app):
    plan = _app()._fb_plan(FMAP)
    assert sum(len(e["staff"]) for k, e in FMAP.items()
               if k != "SOME UNLISTED SUBJECT") == len(plan)


@pytest.mark.parametrize("column", ["faculty_map_json", "fb_open"])
def test_users_migration_columns(isolated_data_dir, column):
    import sqlite3
    conn = sqlite3.connect(f"{isolated_data_dir}/srm.db")
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    finally:
        conn.close()
    assert column in cols, str(cols)


def test_fill_unauthenticated_redirects_to_login(app):
    response = app.app.test_client().post("/api/feedback/fill")
    assert response.status_code == 302 and "/login" in (response.headers.get("Location") or ""), \
        f"status={response.status_code} loc={response.headers.get('Location')}"


def test_fill_no_feedback_data_400(app):
    client = app.app.test_client()
    client.set_cookie("srm_session", app.make_session_token("zz9999"))
    response = client.post("/api/feedback/fill")
    body = response.get_json() or {}
    assert response.status_code == 400 and not body.get("ok"), \
        f"status={response.status_code} body={body}"


def _seed_fill_user(A, netid, fb_open=1, with_session=True):
    conn = A.db()
    conn.execute(
        "INSERT OR REPLACE INTO users(netid, password, faculty_map_json, fb_open) "
        "VALUES(?, 'unused-by-tests', ?, ?)",
        (netid, json.dumps({"DATA STRUCTURES AND ALGORITHMS":
                            {"subject_id": "90001",
                             "staff": [["50001", "Dr.Test One-Theory"]]}}), fb_open))
    if with_session:
        conn.execute("INSERT OR REPLACE INTO portal_sessions(netid, cookies_json, created) "
                     "VALUES(?, ?, ?)",
                     (netid, json.dumps([{"name": "JSESSIONID", "value": "synthetic"}]),
                      int(time.time())))
    conn.commit()
    conn.close()


def test_fill_exception_text_never_echoed(app, monkeypatch):
    HS = _hs()
    netid = "zz9998"
    _seed_fill_user(app, netid)
    client = app.app.test_client()
    client.set_cookie("srm_session", app.make_session_token(netid))

    def _raise(*args, **kwargs):
        raise HS.HttpScraperError("secret-internal-detail-XYZ")

    monkeypatch.setattr(HS, "fill_feedback", _raise)
    response = client.post("/api/feedback/fill")
    body = response.get_data(as_text=True)
    assert response.status_code == 502 and "secret-internal-detail-XYZ" not in body \
        and "feedback submission failed" in body, \
        f"status={response.status_code} body={body[:200]}"


def test_fill_portal_state_refusal_keeps_literal(app, monkeypatch):
    HS = _hs()
    netid = "zz9998"
    _seed_fill_user(app, netid)
    client = app.app.test_client()
    client.set_cookie("srm_session", app.make_session_token(netid))
    monkeypatch.setattr(HS, "fill_feedback",
                        lambda *a, **k: {"error": "portal session expired — sync first"})
    response = client.post("/api/feedback/fill")
    body = response.get_json() or {}
    assert response.status_code == 502 and body.get("error") == "portal session expired — sync first", \
        f"status={response.status_code} body={body}"


@pytest.mark.parametrize("fragment", [
    b'<form id="feedback1"><input id="txtCourseTitle" value="">'
    b'<div class="alert alert-info"> Service closed </div></form>',
    LIVE_CLOSED.encode(),
], ids=["service-closed", "live-2026-10-20"])
def test_harvest_closed_fragment_raises_window_closed(app, monkeypatch, fragment):
    HS = _hs()
    monkeypatch.setattr(HS, "_req", lambda *a, **k: (None, fragment))
    with pytest.raises(HS.FeedbackWindowClosed):
        HS._fb_harvest(None, "https://x.invalid", {}, "zz9997")


def test_feedback_window_closed_is_http_scraper_error(app):
    HS = _hs()
    assert issubclass(HS.FeedbackWindowClosed, HS.HttpScraperError)


def test_harvest_session_dead_is_plain_scraper_error(app, monkeypatch):
    HS = _hs()
    monkeypatch.setattr(HS, "_req", lambda *a, **k: (None, b"<html>youLogin bounced</html>"))
    with pytest.raises(HS.HttpScraperError) as excinfo:
        HS._fb_harvest(None, "https://x.invalid", {}, "zz9997")
    assert not isinstance(excinfo.value, HS.FeedbackWindowClosed)


def _mk_map():
    return {"SOME SUBJECT": {"subject_id": "1", "staff": [["5", "Dr. X-Theory"]]}}


def _raise_exc(exc):
    def _f(*args, **kwargs):
        raise exc
    return _f


@pytest.mark.parametrize("mode,expected", [
    ("map", (_mk_map(), 1)),
    ("closed", (None, 0)),
    ("markup", (None, None)),
    ("crash", (None, None)),
], ids=["real-map", "window-closed", "harvest-failure", "crash"])
def test_fb_cold(app, monkeypatch, mode, expected):
    HS = _hs()
    if mode == "map":
        harvest = lambda *a, **k: _mk_map()
    elif mode == "closed":
        harvest = _raise_exc(HS.FeedbackWindowClosed("closed"))
    elif mode == "markup":
        harvest = _raise_exc(HS.HttpScraperError("markup"))
    else:
        harvest = _raise_exc(ValueError("boom"))
    monkeypatch.setattr(HS, "_fb_harvest", harvest)
    assert HS._fb_cold(None, "", {}, "n") == expected


_EX = {"personal_details_json": "{}", "subjects_json": "{}", "marks_json": "[]",
       "exam_schedule_json": "[]", "faculty_map_json": "{}", "fb_open": 0}
_EX2 = {k: v for k, v in _EX.items() if k != "fb_open"}


@pytest.mark.parametrize("existing,fresh,expected", [
    (_EX, {"fb_open": 1}, 1),
    (dict(_EX, fb_open=1), {"fb_open": 0}, 0),
    (_EX, {}, 0),
    (dict(_EX, fb_open=1), {}, 1),
    (None, {}, 1),
    (_EX2, {}, 1),
], ids=["learned-open", "service-closed", "hot-sync-preserve-0",
        "unknown-failure-preserve-1", "first-fetch-default", "pre-v16-no-column"])
def test_merge_fetch_result_fb_open(app, existing, fresh, expected):
    assert _app()._merge_fetch_result(existing, fresh)[5] == expected


def test_fill_fb_open_zero_409_no_portal_contact(app, monkeypatch):
    HS = _hs()
    netid = "zz9996"
    _seed_fill_user(app, netid, fb_open=0, with_session=False)

    def _boom(*args, **kwargs):
        raise AssertionError("portal contacted while the window is closed")

    monkeypatch.setattr(HS, "fill_feedback", _boom)
    client = app.app.test_client()
    client.set_cookie("srm_session", app.make_session_token(netid))
    response = client.post("/api/feedback/fill")
    body = response.get_json() or {}
    assert response.status_code == 409 and not body.get("ok") \
        and "closed on the portal" in body.get("error", ""), \
        f"status={response.status_code} body={body}"


def _render_with_fb_open(app, value):
    netid = "zz9995"
    _seed_fill_user(app, netid, fb_open=value, with_session=False)
    client = app.app.test_client()
    client.set_cookie("srm_session", app.make_session_token(netid))
    return client.get("/").get_data(as_text=True)


def test_render_fb_open_zero_no_cta(app):
    assert "fb-cta" not in _render_with_fb_open(app, 0)


def test_render_fb_open_zero_no_modal(app):
    assert "fb-modal" not in _render_with_fb_open(app, 0)


def test_render_fb_open_zero_teachers_still_rendered(app):
    html = _render_with_fb_open(app, 0)
    assert "Teachers" in html and "Dr. Test One" in html


def test_render_fb_open_one_restores_cta_and_modal(app):
    html = _render_with_fb_open(app, 1)
    assert "fb-cta" in html and "fb-modal" in html


@pytest.mark.parametrize("fragment,expected", [
    (LIVE_CLOSED, "closed"),
    (LIVE_CLOSED.replace("Service period deactivated", "SERVICE PERIOD DEACTIVATED"), "closed"),
    ('<form id="feedback1"><input id="txtCourseTitle" value="">'
     "<div>The form window is no longer active</div></form>", "closed"),
    ('<div class="alert alert-info"> Service closed </div>', "closed"),
    (FRAG, "open"),
    ("<html>youLogin bounced</html>", "dead"),
    ("<div>something else entirely</div>", "broken"),
], ids=["live-2026-10-20", "case-insensitive", "drifted-wording", "service-closed",
        "open-form", "login-bounce", "no-shell"])
def test_fb_frag_state(app, fragment, expected):
    assert _hs()._fb_frag_state(fragment) == expected


def test_live_capture_harvest_raises_window_closed(app, monkeypatch):
    HS = _hs()
    monkeypatch.setattr(HS, "_req", lambda *a, **k: (None, LIVE_CLOSED.encode()))
    with pytest.raises(HS.FeedbackWindowClosed):
        HS._fb_harvest(None, "https://x.invalid", {}, "zz9997")


@pytest.mark.parametrize("body,expected", [
    (LIVE_CLOSED.encode(), 0),
    (FRAG.encode(), 1),
    (b"<html>youLogin bounced</html>", None),
], ids=["closed", "open", "dead-session"])
def test_fb_probe(app, monkeypatch, body, expected):
    HS = _hs()
    monkeypatch.setattr(HS, "_req", lambda *a, **k: (None, body))
    assert HS._fb_probe(None, "https://x.invalid", {}, "n") == expected


def test_fb_probe_transport_failure_preserves_stored(app, monkeypatch):
    HS = _hs()

    def _transport_err(*args, **kwargs):
        raise HS.HttpScraperError("connection reset")

    monkeypatch.setattr(HS, "_req", _transport_err)
    assert HS._fb_probe(None, "https://x.invalid", {}, "n") is None


def _selfheal_client(app, monkeypatch):
    HS = _hs()
    netid = "zz9994"
    _seed_fill_user(app, netid, fb_open=1)
    monkeypatch.setattr(HS, "fill_feedback", lambda *a, **k: {
        "error": "the mid-sem feedback window is closed on the portal — nothing submitted",
        "closed": True})
    client = app.app.test_client()
    client.set_cookie("srm_session", app.make_session_token(netid))
    return client, netid


def test_portal_confirmed_closed_409(app, monkeypatch):
    client, _ = _selfheal_client(app, monkeypatch)
    response = client.post("/api/feedback/fill")
    body = response.get_json() or {}
    assert response.status_code == 409 and not body.get("ok") \
        and "closed on the portal" in body.get("error", ""), \
        f"status={response.status_code} body={body}"


def test_self_heal_flips_fb_open(app, monkeypatch):
    client, netid = _selfheal_client(app, monkeypatch)
    client.post("/api/feedback/fill")
    conn = app.db()
    try:
        row = conn.execute("SELECT fb_open FROM users WHERE netid=?", (netid,)).fetchone()
    finally:
        conn.close()
    assert row and row[0] == 0, repr(row)