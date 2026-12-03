"""Tests for the end-sem schedule probe (ScribeInner leak).

Fixture HTML is SYNTHETIC — mirrors the live Sep 27 2026 structure exactly
(checkbox td + 6 data columns / 'No subject found' empty marker) with fake
subject codes and dates. Never commit real leaked schedule rows.

Self-contained: temp DATA_DIR, no server/network.
"""
import json
from datetime import datetime

import pytest

ROW = """<tr>
    <td><div class="form-check">
        <input type="checkbox" class="form-check-input clsScribeCheck" id="rdnSubjectList{n}"
               onchange="funCalculateAmount()" value="{sid}" data-amount="300.00">
    </div></td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{code}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{name}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{date}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">AN</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">T-EXT</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">300.00</td>
</tr>"""

FULL_PAGE = ('<div class="table-responsive"><table class="table"><thead>'
             '<tr><th colspan="7" class="bg-custom text-white">Subjects List</th></tr>'
             '<tr class="alert-primary"><th></th><th>Subject Code</th>'
             '<th>Subject Description</th><th>Date</th><th>Session</th>'
             '<th>Type</th><th>Scribe Amount</th></tr></thead><tbody>'
             + ROW.format(n=1, sid="40001", code="21AAA101J", name="TEST SUBJECT ONE", date="15-11-2029")
             + ROW.format(n=2, sid="40002", code="21BBB102T", name="TEST SUBJECT TWO", date="16-11-2029")
             + ROW.format(n=3, sid="40003", code="21CCC103P", name="TEST SUBJECT THREE", date="17-11-2029")
             + ROW.format(n=4, sid="40004", code="21DDD104T", name="TEST SUBJECT FOUR", date="18-11-2029")
             + "</tbody></table></div>")

EMPTY_PAGE = ('<div class="table-responsive"><table class="table"><thead><tr>'
              '<th colspan="7">Subjects List</th></tr></thead><tbody><tr><td colspan="7">'
              'No subject found</td></tr></tbody></table></div>')

BLANK_ROW = """<tr>
    <td><div class="form-check"><input type="checkbox" class="form-check-input clsScribeCheck"
        id="rdnSubjectList{n}" onchange="funCalculateAmount()" value="{sid}" data-amount="300.00"></div></td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{code}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{name}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})"></td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})"></td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">T-EXT</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">300.00</td>
</tr>"""
BLANKED_PAGE = ('<div class="table-responsive"><table class="table"><tbody>'
                + BLANK_ROW.format(n=1, sid="39033", code="21CSC201J", name="DATA STRUCTURES AND ALGORITHMS")
                + BLANK_ROW.format(n=2, sid="39034", code="21CSC202J", name="OPERATING SYSTEMS")
                + "</tbody></table></div>")

ETT_ROW = """<tr>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">III</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{code}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{name}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})">{datecell}</td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})"></td>
    <td style="cursor: pointer;" onclick="funOnclickSubjectListTr({n})"></td>
</tr>"""
OFFICIAL_ETT = ('<html><head><title>Strike Out Grid Example</title></head><body>'
                '<div class="table-responsive"><table class="table"><tbody>'
                + ETT_ROW.format(n=1, code="21AAA101J", name="TEST SUBJECT ONE",
                                 datecell="25-NOV-2026 AN  (02:00-05:00)")
                + ETT_ROW.format(n=2, code="21BBB102T", name="TEST SUBJECT TWO",
                                 datecell="26-NOV-2026 AN  (02:00-05:00)")
                + ETT_ROW.format(n=3, code="21CCC103P", name="TEST SUBJECT THREE",
                                 datecell="- -")
                + "</tbody></table></div></body></html>")
OFFICIAL_EMPTY = ('<html><head><title>Strike Out Grid Example</title></head><body>'
                  '<div class="table-responsive"><table class="table"><tbody>'
                  '<tr><td colspan="8">No subjects found</td></tr>'
                  '</tbody></table></div></body></html>')

HDR_ETT = """<table><tbody><tr><th>Sem/Year/Trim</th><th>Subject Code</th>
<th>Subject Description</th><th>Date &amp; Session</th><th>Hall No.</th>
<th>Seat No.</th><th>November -2026</th></tr>
<tr><td>III</td><td>21AAA101J</td><td>TEST SUBJECT A</td>
<td>25-NOV-2026 AN  (02:00-05:00)</td><td>12</td><td>08</td><td></td></tr>
<tr><td>III</td><td>21BBB102J</td><td>TEST SUBJECT B</td>
<td>26-NOV-2026 FN  (09:30-12:30)</td><td>12</td><td>09</td><td></td></tr>
</tbody></table>"""

DRIFT = ("<table><tr><th>A</th><th>B</th><th>C</th><th>D</th></tr>"
         "<tr><td>1</td><td>2</td><td>3</td><td>4</td></tr></table>")


@pytest.fixture(autouse=True)
def _app_imports(isolated_data_dir):
    """Import app modules only after the per-test DATA_DIR is in place."""
    global push_store, _exam_events, _notify_exam_events, parse_exam_schedule
    global parse_exam_timetable, _merge_exam_results, _merge_official_rows
    global exam_candidates
    from app import push_store as _push_store
    from app.app import _exam_events as _ee
    from app.app import _notify_exam_events as _nee
    from app.app import parse_exam_schedule as _pes
    from app.app import parse_exam_timetable as _pet
    from app.http_scraper import _merge_exam_results as _mer
    from app.http_scraper import _merge_official_rows as _mor
    from app.http_scraper import exam_candidates as _ec

    push_store = _push_store
    _exam_events = _ee
    _notify_exam_events = _nee
    parse_exam_schedule = _pes
    parse_exam_timetable = _pet
    _merge_exam_results = _mer
    _merge_official_rows = _mor
    exam_candidates = _ec
    yield


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test in this module may reach the portal."""
    monkeypatch.setenv("SCOPE_FEATURES", "off")
    monkeypatch.setenv("AUTO_SYNC_STALE_S", "0")


# 1. full page -> 4 rows, exact fields
def test_full_page_row_count():
    rows = parse_exam_schedule(FULL_PAGE)
    assert len(rows) == 4, f"got {len(rows)}"


def test_full_page_fields_exact():
    rows = parse_exam_schedule(FULL_PAGE)
    assert rows and rows[0] == {"code": "21AAA101J", "name": "TEST SUBJECT ONE",
                                "date": "15-11-2029", "session": "AN", "type": "T-EXT"}, rows[:1]


def test_checkbox_cell_not_leaked_into_code():
    rows = parse_exam_schedule(FULL_PAGE)
    assert all(r["code"][:3] == "21A" or r["code"][:2] in ("21",) for r in rows)


def test_amount_column_not_captured():
    rows = parse_exam_schedule(FULL_PAGE)
    assert all("300" not in r["type"] for r in rows)


# 2. empty marker -> []
@pytest.mark.parametrize("page", [
    EMPTY_PAGE,
    "No subject found",
    None,
    "",
], ids=["empty marker", "bare text", "None", "empty string"])
def test_empty_page_yields_empty_list(page):
    assert parse_exam_schedule(page) == []


# 3. junk does not throw and yields []
@pytest.mark.parametrize("page", [
    "<html><body>maintenance</body></html>",
    "<form id='youLogin'></form>",
], ids=["junk", "login page"])
def test_junk_yields_empty_list(page):
    assert parse_exam_schedule(page) == []


# 4. candidate windows (Sep 27 2026 — the verified live window)
def test_candidate_windows_sep_2026():
    c927 = exam_candidates(datetime(2026, 9, 27))
    assert (11, 2026) in c927, c927
    assert (12, 2026) in c927, c927
    assert (5, 2026) not in c927, c927
    assert (11, 2027) not in c927, c927
    assert len(c927) <= 6, c927


# 5. year rollover: Jan 5 2027 must still probe the Dec-2026 session
def test_candidate_windows_jan_2027_rollover():
    c0105 = exam_candidates(datetime(2027, 1, 5))
    assert (12, 2026) in c0105, c0105
    assert (4, 2027) in c0105, c0105


# 6. even-sem season: Apr 2027 probes its own window
def test_candidate_windows_apr_2027():
    c0401 = exam_candidates(datetime(2027, 4, 1))
    assert (5, 2027) in c0401, c0401
    assert (6, 2027) in c0401, c0401


# 7. merge: dedupe across overlapping windows, sort by real date
def test_merge_dedupes_windows():
    merged = _merge_exam_results([((11, 2026), FULL_PAGE), ((12, 2026), FULL_PAGE)])
    assert merged is not None and len(merged) == 4, merged


def test_merge_sorted_by_date():
    merged = _merge_exam_results([((11, 2026), FULL_PAGE), ((12, 2026), FULL_PAGE)])
    assert merged and [r["date"] for r in merged] == \
        sorted((r["date"] for r in merged), key=lambda d: (d[6:], d[3:5], d[:2])), merged


def test_merge_sorts_nov_before_dec():
    unsorted_page = EMPTY_PAGE.replace(
        "No subject found", "") + ROW.format(n=9, sid="40009", code="21ZZZ999T",
                                             name="LATE EXAM", date="02-12-2029")
    m2 = _merge_exam_results([((11, 2026), FULL_PAGE), ((12, 2026), unsorted_page)])
    assert m2 and m2[-1]["date"] == "02-12-2029", m2


# 8. merge contract: all-transport-fail -> None (preserve), garbage -> None
def test_merge_all_none_preserves():
    assert _merge_exam_results([None, None]) is None


def test_merge_garbage_is_none():
    assert _merge_exam_results([((11, 2026), "<html>blocked</html>")]) is None


def test_merge_clean_empty_is_empty_list():
    assert _merge_exam_results([((11, 2026), EMPTY_PAGE)]) == []


# 9. Oct 2026 incident: portal lists subjects but blanked Date/Session cells.
#    That is NOT a clean empty — treating it as one wiped stored schedules.
def test_blanked_dates_preserve():
    assert _merge_exam_results([((11, 2026), BLANKED_PAGE)]) is None


def test_blanked_plus_clean_empty_preserves():
    assert _merge_exam_results([((11, 2026), BLANKED_PAGE),
                                ((12, 2026), EMPTY_PAGE)]) is None


def test_blanked_alongside_real_rows_real_wins():
    assert _merge_exam_results([((11, 2026), FULL_PAGE),
                                ((12, 2026), BLANKED_PAGE)]) is not None


# 10. Official Exam Time Table (iden=126, verified live Oct 7 2026) —
#     `DD-MMM-YYYY AN  (02:00-05:00)` cells; subjects without a slot = `- -`.
#     Synthetic fixture, fake codes; mirrors the live row shape exactly.
def test_official_timetable_parses_dated_rows_only():
    ett = parse_exam_timetable(OFFICIAL_ETT)
    assert len(ett) == 2, ett


def test_official_timetable_date_format():
    ett = parse_exam_timetable(OFFICIAL_ETT)
    assert ett and ett[0]["date"] == "25-11-2026", ett and ett[0]["date"]


def test_official_timetable_session_extracted():
    ett = parse_exam_timetable(OFFICIAL_ETT)
    assert ett and ett[0]["session"] == "AN"


def test_official_timetable_clock_slot_extracted():
    ett = parse_exam_timetable(OFFICIAL_ETT)
    assert ett and ett[0]["slot"] == "02:00-05:00"


def test_official_timetable_pending_rows_dropped():
    ett = parse_exam_timetable(OFFICIAL_ETT)
    assert not any(r["code"] == "21CCC103P" for r in ett)


@pytest.mark.parametrize("page", [
    OFFICIAL_EMPTY,
    "<html>x</html>",
], ids=["official empty", "garbage"])
def test_official_timetable_empty_or_garbage(page):
    assert parse_exam_timetable(page) == []


def test_official_timetable_fn_morning_slot():
    ett_fn = parse_exam_timetable(ETT_ROW.format(
        n=5, code="21DDD104T", name="FN SUB", datecell="01-DEC-2026 FN  (09:30-12:30)"))
    assert ett_fn and ett_fn[0]["session"] == "FN" \
        and ett_fn[0]["slot"] == "09:30-12:30", ett_fn


# 11. merge: official wins per code; scribe fills official-pending subjects
@pytest.fixture
def merged_official():
    return _merge_exam_results([((11, 2026), FULL_PAGE)], official_html=OFFICIAL_ETT)


def test_official_plus_scribe_merge_row_count(merged_official):
    assert merged_official is not None and len(merged_official) == 4, merged_official


def test_official_replaces_scribe_row_for_same_code(merged_official):
    assert merged_official and not any(
        r["code"] == "21AAA101J" and r.get("slot", "") == "" for r in merged_official), \
        merged_official


def test_scribe_fills_official_pending_code(merged_official):
    assert merged_official and any(
        r["code"] == "21CCC103P" and r.get("slot", "") == "" for r in merged_official), \
        merged_official


def test_scribe_fills_code_absent_from_official(merged_official):
    assert merged_official and any(r["code"] == "21DDD104T" for r in merged_official), \
        merged_official


def test_official_alone():
    only_off = _merge_exam_results([], official_html=OFFICIAL_ETT)
    assert only_off is not None and len(only_off) == 2, only_off


def test_official_empty_scribe_wins():
    off_empty = _merge_exam_results([((11, 2026), FULL_PAGE)], official_html=OFFICIAL_EMPTY)
    assert off_empty is not None and len(off_empty) == 4, off_empty


def test_official_garbage_scribe_wins():
    got = _merge_exam_results([((11, 2026), FULL_PAGE)], official_html="<html>blocked</html>")
    assert got is not None


def test_official_table_no_transport_no_scribe():
    assert _merge_exam_results([None, None], official_html=OFFICIAL_EMPTY) is None


# ── 12. official-timetable adaptability: header-driven columns ──────────────
@pytest.fixture
def header_rows():
    return parse_exam_timetable(HDR_ETT)


def test_header_row_parses_two_rows(header_rows):
    assert header_rows is not None and len(header_rows) == 2, header_rows


def test_header_row_hall_seat(header_rows):
    assert header_rows and header_rows[0]["hall"] == "12" \
        and header_rows[0]["seat"] == "08", header_rows


def test_header_row_fn_session_slot(header_rows):
    assert header_rows and header_rows[1]["session"] == "FN" \
        and header_rows[1]["slot"] == "09:30-12:30", header_rows


def test_extra_column_inserted_resolves_by_header():
    # portal INSERTS an extra column (header + rows both grow) -> known fields
    # still resolve
    extra_ett = (HDR_ETT.replace("<th>Date &amp; Session</th>",
                                 "<th>Reporting Time</th><th>Date &amp; Session</th>")
                 .replace("<td>25-NOV-2026", "<td>08:45</td><td>25-NOV-2026")
                 .replace("<td>26-NOV-2026", "<td>08:45</td><td>26-NOV-2026"))
    extra_rows = parse_exam_timetable(extra_ett)
    assert extra_rows and len(extra_rows) == 2 and extra_rows[0]["date"] == "25-11-2026" \
        and extra_rows[0]["hall"] == "12", extra_rows


def test_hall_column_gone_no_positional_guessing():
    # header present but Hall No. column GONE -> "" (no positional guessing)
    nohall_ett = HDR_ETT.replace("<th>Hall No.</th>", "").replace("<td>12</td>", "")
    nohall_rows = parse_exam_timetable(nohall_ett)
    assert nohall_rows and nohall_rows[0]["hall"] == "" \
        and nohall_rows[0]["seat"] == "08", nohall_rows


def test_drifted_table_preserves_not_wipes():
    # table present but nothing parses (label drift) -> None, never a clean empty
    assert parse_exam_timetable(DRIFT) is None


def test_live_room_and_seat_cells():
    # live Nov 2026 shape: Hall No. blank, then a ROOM cell ('219 SECOND FLOOR
    # Academic Building Second Floor') then a SEAT cell ('6')
    live_seat_ett = HDR_ETT.replace(
        "<td>25-NOV-2026 AN  (02:00-05:00)</td><td>12</td><td>08</td>",
        "<td>25-NOV-2026 AN  (02:00-05:00)</td><td></td>"
        "<td>219<br>SECOND FLOOR<span>Academic Building Second Floor</span></td><td>6</td>")
    live_rows = parse_exam_timetable(live_seat_ett)
    assert live_rows and live_rows[0]["hall"] == "219", str(live_rows)
    assert live_rows and live_rows[0]["seat"] == "6", str(live_rows)


def test_drift_with_scribe_rows_applies_scribe():
    drift_scribe = _merge_exam_results([((11, 2026), FULL_PAGE)], official_html=DRIFT)
    assert drift_scribe is not None \
        and {r["code"] for r in drift_scribe} >= {"21AAA101J", "21BBB102T"}, drift_scribe


def test_drift_without_scribe_preserves():
    assert _merge_exam_results([], official_html=DRIFT) is None


# ── 13. transition detector (_exam_events) ──────────────────────────────────
@pytest.fixture
def events():
    est = [{"code": "21AAA101J", "date": "25-11-2026", "session": "AN"}]
    off = [{"code": "21AAA101J", "date": "25-11-2026", "session": "AN",
            "slot": "02:00-05:00"}]
    ev = _exam_events(json.dumps(est), off)
    off_h = [dict(off[0], hall="12", seat="08")]
    hv = _exam_events(json.dumps(off), off_h)
    return est, off, ev, off_h, hv


def test_release_event_fires(events):
    _est, _off, ev, _off_h, _hv = events
    assert len(ev) == 1 and ev[0]["claim"] == "official-25-11-2026", ev


def test_release_body_first_exam_date(events):
    _est, _off, ev, _off_h, _hv = events
    assert "25 Nov" in ev[0]["body"], ev[0]


def test_release_claim_stable(events):
    est, off, ev, _off_h, _hv = events
    assert _exam_events(json.dumps(est), off)[0]["claim"] == ev[0]["claim"]


def test_fresh_user_no_release_note(events):
    _est, off, _ev, _off_h, _hv = events
    assert _exam_events(None, off) == []


def test_official_to_official_no_event(events):
    _est, off, _ev, _off_h, _hv = events
    assert _exam_events(json.dumps(off), off) == []


def test_hall_publication_fires_one_event(events):
    _est, _off, _ev, _off_h, hv = events
    assert len(hv) == 1 and hv[0]["claim"].startswith("hall-"), hv


def test_hall_body_names_room_and_seat(events):
    _est, _off, _ev, _off_h, hv = events
    assert "Hall 12" in hv[0]["body"] and "Seat 08" in hv[0]["body"], hv[0]


def test_same_hall_state_no_event(events):
    _est, _off, _ev, off_h, _hv = events
    assert _exam_events(json.dumps(off_h), off_h) == []


def test_room_change_renotifies_with_new_claim(events):
    _est, _off, _ev, off_h, hv = events
    hv2 = _exam_events(json.dumps(off_h), [dict(off_h[0], hall="14", seat="09")])
    assert len(hv2) == 1 and hv2[0]["claim"] != hv[0]["claim"], (hv, hv2)


def test_release_and_hall_together(events):
    est, _off, _ev, off_h, _hv = events
    assert len(_exam_events(json.dumps(est), off_h)) == 2


# ── 14. notifier: at-most-once claims + payload shape ───────────────────────
class _FakeSender:
    def __init__(self):
        self.payloads = []

    def __call__(self, jobs, deadline):
        for j in jobs:
            j["outcome"] = {"ok": True, "http_status": 201}
            self.payloads.append(j["payload"])
        return jobs


@pytest.fixture
def sent(app):
    push_store.upsert_subscription("zz9999", "https://push.example/ep1", "p256dh", "auth", "DUT")
    return _FakeSender()


@pytest.fixture
def conf():
    return {"enabled": True, "configured": True, "dry_run": False, "allow": set()}


def test_event_push_sends_once(sent, conf, events):
    _est, _off, ev, _off_h, _hv = events
    n1 = _notify_exam_events("zz9999", ev, conf=conf, send_batch=sent)
    assert n1 == 1 and len(sent.payloads) == 1, (n1, sent.payloads)


def test_payload_shape(sent, conf, events):
    _est, _off, ev, _off_h, _hv = events
    _notify_exam_events("zz9999", ev, conf=conf, send_batch=sent)
    p = sent.payloads[0] if sent.payloads else {}
    assert {"title", "body", "tag", "url"} <= set(p) and p.get("url") == "/", p


def test_second_call_claim_blocks(sent, conf, events):
    _est, _off, ev, _off_h, _hv = events
    _notify_exam_events("zz9999", ev, conf=conf, send_batch=sent)
    assert _notify_exam_events("zz9999", ev, conf=conf, send_batch=sent) == 0


def test_dry_run_sends_nothing_and_keeps_claim(sent, conf, events):
    _est, _off, _ev, _off_h, hv = events
    assert _notify_exam_events("zz9999", hv, conf=dict(conf, dry_run=True),
                               send_batch=sent) == 0
    assert _notify_exam_events("zz9999", hv, conf=conf, send_batch=sent) == 1


def test_no_subscriptions_nothing_sent(sent, conf, events):
    _est, _off, ev, _off_h, _hv = events
    assert _notify_exam_events("nobody-here", ev, conf=conf, send_batch=sent) == 0


def test_exam_updates_muted_keeps_claim(sent, conf, events):
    # per-type pref: notify_exams=0 mutes WITHOUT consuming the one-shot claim
    _est, _off, _ev, _off_h, _hv = events
    hv2_off = [dict(_off[0], hall="14", seat="09")]
    hv2 = _exam_events(json.dumps(_off), hv2_off)
    push_store.set_settings("zz9999", notify_exams=False)
    assert _notify_exam_events("zz9999", hv2, conf=conf, send_batch=sent) == 0
    push_store.set_settings("zz9999", notify_exams=True)
    assert _notify_exam_events("zz9999", hv2, conf=conf, send_batch=sent) == 1


# ── 15. per-window official fetch: hall/seat arrives only for the requested month
def test_merge_official_rows_dedupes_and_keeps_hall_seat():
    off_rows = _merge_official_rows([((11, 2026), HDR_ETT), ((12, 2026), HDR_ETT), None])
    assert len(off_rows) == 2, str(off_rows)
    assert off_rows and off_rows[0]["hall"] == "12" \
        and off_rows[0]["seat"] == "08", str(off_rows)


def test_merge_official_rows_tolerates_junk_window():
    assert _merge_official_rows([None, ((11, 2026), "")]) == []


def test_official_rows_merge_into_scribe():
    off_rows = _merge_official_rows([((11, 2026), HDR_ETT), ((12, 2026), HDR_ETT), None])
    merged_rows = _merge_exam_results([((11, 2026), FULL_PAGE)], official_rows=off_rows)
    assert merged_rows is not None \
        and {r["code"] for r in merged_rows} >= {"21AAA101J", "21BBB102J"}, str(merged_rows)


# ── 16. official fetch only for the windows the scribe probe listed
def test_official_fetched_only_for_scribe_windows(monkeypatch):
    import app.http_scraper as H

    calls = []
    monkeypatch.setattr(
        H, "_official_exam_post",
        lambda o, b, x, m, y: (calls.append((m, y)), ((m, y), HDR_ETT))[1])
    only_rows = H._official_exam_rows(None, None, None,
                                      [((11, 2026), FULL_PAGE),
                                       ((12, 2026), "<html>x</html>"), None])
    assert calls == [(11, 2029)], str(calls)
    assert len(only_rows) == 2, str(only_rows)
    calls.clear()
    assert H._official_exam_rows(None, None, None, []) == [] and calls == [], str(calls)