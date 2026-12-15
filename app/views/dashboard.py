"""The dashboard page: one view model, one presentation, nine routes.

Extracted from app/app.py (facade pump, cycle E). `panel_data` is the app's
main data screen — attendance, marks, timetable, exams, fees, academics,
campus, the ticker — as one dict; `index` renders a panel from it, and the
/api/<panel> endpoints (P50) serve slices of the SAME dict as JSON, so the
page and the offline store cannot disagree. It lives here because it is a
VIEW: it only reads, joins and shapes.

`_load_component_tags`, `_week_marks` and `_exams_view` travel with it: nothing
outside the dashboard renders those three, so they are part of this page's view
model rather than general helpers.

`APP_VERSION` is read here too — the login badge and the dashboard both need it,
and one reader means the two cannot drift.
"""
import json
import os
import time
from datetime import date, datetime, timedelta

from flask import abort, redirect, render_template, request

from ..auth import get_current_user
from ..auto_sync import auto_sync_kick_if_stale
from ..db import component_tags, day_slots, group_id, group_slots, group_subjects, user_dashboard, user_password, user_portal_fees, user_scope_data
from ..db import jload as _jload
from ..portal.parsers.common import _class_key, _group_key
from ..portal.parsers.feedback import _fb_plan
from ..scope.ops import enabled_features
from ..scope_sync import _scope_sync_kick_if_stale, _scope_sync_state, scope_sync_running
from ..security import require_login
from ..usage_metrics import _track
from . import academics_island, campus_island, fees_island, settings_island
from .academics import academics_view
from .attendance import (
    _absences_view,
    _attendance_budgets,
    _attendance_index,
    _course_view,
    _join_attendance,
    _month_view,
    _title_case,
    _weekly_slots,
    hourwise_view,
)
from .attendance_island import block as _attendance_block
from .attendance_island import label as _att_label
from .attendance_island import nudge as _att_nudge
from .attendance_island import pole as _att_pole
from .campus import campus_view
from .dashboard_island import block as _island_block
from .dashboard_island import props as _island_props
from .faculty import faculty_view as faculty_tab_view
from .fees import _fees_view
from .helper import helper_view
from .layout import LAYOUT, WIDGETS, session_netid
from .marks import _marks_summary, _marks_view, _scope_marks
from .marks_island import block as _marks_block
from .profile import merge_personal, scope_profile
from .sync_age import caption as _sync_age_caption
from .sync_age import island_props as _sync_age_props
from .ticker import _today_brief, _today_ticker, _week_updates
from .timetable import (
    _budget_rows,
    _teacher_groups,
    _tt_editor_enabled,
    _tt_fetched_at,
    timetable_html,
)

with open(os.path.join(os.path.dirname(__file__), "..", "..", "VERSION")) as _vf:
    APP_VERSION = _vf.read().strip()


# Accept markers that mean "a document was rendered, but nobody navigated".
_NAV_SKIP_MARKERS = ("text/x-soft-nav", "text/x-osrm-snapshot")


@require_login
def index(active_panel="dashboard"):
    netid = get_current_user()
    if not netid:
        # race: require_login validated, then the row vanished before this
        # re-read (logout in another tab mid-request) — redirect, not 500.
        return redirect("/login")
    # ONE navigation, counted once — and only a real one. This is the only
    # place that serves a document, and the ten wrappers above all come through
    # it, so a page load is one row no matter how many /api/<panel> feeds then
    # hydrate it. panel_data() used to carry this line and has 12 callers, nine
    # of them JSON feeds, so one load recorded up to ten "opened the app" rows:
    # hydration, an island fetch and a retried feed all counted as a visit.
    #
    # Two client fetches render a full document WITHOUT the user navigating, and
    # both are marked in Accept so this line can tell them apart:
    #   text/x-soft-nav      the bundle fetching a route to swap it in place (and
    #                        the identical hover prefetch) — the swap reports
    #                        itself through the beacon, see track_tab
    #   text/x-osrm-snapshot the offline snapshot warm, which re-renders every
    #                        panel 4 s after load to fill the device cache
    # Neither is a navigation, so neither may add a row. `target` is the panel
    # route name (a closed set: the ten wrappers below).
    if not any(_NAV_SKIP in request.headers.get("Accept", "") for _NAV_SKIP in _NAV_SKIP_MARKERS):
        _track("page_view", target=active_panel, user=netid)
    return presentation(panel_data(netid, active_panel))


# Keys in the view model that carry something identifying about one student.
# The offline shell keeps the page's SHAPE and drops every one of these, so the
# result can be cached in the HTTP cache without the October leak coming back.
_PII_KEYS = (
    "netid", "student_name", "personal_data", "scope_fields", "data",
    "courses", "monthly", "hourwise", "fees", "campus", "academics",
    "schedule", "marks_view", "marks_summary", "exams", "faculty_view",
    "fb_plan", "attendance", "has_budgets", "dash", "wctx",
    "last", "last_epoch", "hours_old", "helper", "directory",
)


def shell(active_panel="dashboard"):
    """The offline shell: the panel page with every personal VALUE blanked.

    Why not scrub the rendered HTML: a regex over output silently misses the day
    someone adds a field to a template. This blanks the view model instead, so
    the template renders its own empty states and never held the data.

    The subtlety is that `presentation()` GATES on this model — `campus["show"]`,
    `fees` and `academics` must stay truthy or the panel 404s, and
    `merge_personal()` needs `personal_data`/`scope_fields` to be dicts. So the
    STRUCTURE is preserved and only leaf values are emptied: a shell looks like
    the real page with every number, name and row replaced by an empty value.
    """
    netid = get_current_user()
    if not netid:
        return redirect("/login")

    vm = panel_data(netid, active_panel, shell_mode=True)

    def blank(value):
        """Keep containers and the flags gates read; empty everything else."""
        if isinstance(value, dict):
            return {k: blank(v) for k, v in value.items()}
        if isinstance(value, list):
            return []
        if isinstance(value, bool):
            return value            # `show`/`has_*` flags are structure, not data
        if isinstance(value, str):
            return ""
        if isinstance(value, (int, float)):
            return 0
        return None

    for k in _PII_KEYS:
        if k in vm:
            vm[k] = blank(vm[k])
    vm["student_name"] = ""
    vm["netid"] = ""
    vm["is_shell"] = True
    return presentation(vm)


def _shell_off(vm, rendered):
    """In shell mode an island prop block must be EMPTY, not merely data-free.

    The blocks still serialize a `<script type="application/json">` even with no
    rows, and the shell's whole contract is "no payloads in the page". A helper
    at the call sites beats five separate conditionals that someone can forget.
    """
    return "" if vm.get("is_shell") else rendered


def _creds_usable(netid):
    """True only when this account's stored portal password still decrypts.

    /api/refresh can answer nothing but 401 in every other case (no row, or a
    blob the current Fernet keys cannot read — a key rotation), and the browser
    logs every 401 as a console error on the page that fired it. The background
    auto-sync therefore needs to know BEFORE it fetches: see the `can-sync` meta
    tag and web/src/data/background.ts (W5.4: it used to be app/static/dash.js).
    (E4: zero console errors on every route, including the not-yet-synced
    account.)
    """
    from ..crypto import decrypt_pw
    row = user_password(netid)
    return bool(row and decrypt_pw(row["password"] or ""))


def dashboard_island_payload(vm, netid):
    """The dashboard grid's island props — ONE computation, two consumers.

    presentation() renders the inert `#island-dashboard` block from this, and
    /api/dashboard (app/blueprints/panels.py) serves the identical JSON. That is
    what lets a sync repaint the grid from DATA: the island refetches this
    payload and Preact patches the numbers, instead of the browser downloading
    the route's markup again and swapping <main> out (which is what destroyed
    the user's scroll position).
    """
    return _island_props(
        profile={"netid": netid, "name": vm["student_name"] or netid,
                 "email": vm["dash"]["email"], "reg_no": vm["dash"]["reg_no"]},
        ticker=_today_ticker(vm["group_key"], vm["exams"]), week=vm["dash"]["week"],
        budgets=vm["wctx"]["budgets"], marks_summary=vm["marks_summary"],
        exams=vm["exams"], teach_groups=vm["wctx"]["teach_groups"],
        fb_plan=vm["fb_plan"])


def panel_has_data(vm):
    """Does the active gated panel have anything to render? ONE rule.

    Used by presentation() for the page's 404 and by /api/<panel>
    (blueprints/panels.py) for its 404, so the page and its data can never
    disagree about whether a panel exists.

    A panel with no rows still "exists" while a SCOPE sync is IN FLIGHT: a
    first sign-in paints "/" before the background SCOPE fetch has run, and
    404ing a link the user then clicks is a blank screen instead of "loading".

    Deliberately `sync_running`, not `scope_sync_due`: the latter is derived
    from the blob, so an account that synced and genuinely has nothing is just
    as "due" as one that never synced. Only a live run knows more is coming.
    When it ends with nothing behind it, the 404 is honest again.
    """
    return nav_tabs(vm).get(vm["panel"], True) or scope_sync_running(vm["netid"])


def nav_tabs(vm):
    """Gated tab id -> does its panel have data AND is the feature enabled?

    Read by presentation() (the page's 404), /api/<panel> (the feed's 404) and
    /api/nav (which data-gated links the client may activate). Keeping it in one
    function is why those three can never disagree.

    The feature gate is NOT repeated here: campus_view(), academics_view() and
    _fees_view() already return nothing when their feature is off, so "has data"
    IS "the feature is on and there is something to show". Re-gating on
    enabled_features() made this disagree with a view model built under a
    different SCOPE_FEATURES and 404'd /campus on a seeded account.
    nav_on() is the one that answers "is the feature enabled".
    """
    return {"campus": bool(vm["campus"]["show"]), "academics": bool(vm["academics"]),
            "fees": bool(vm["fees"])}


def nav_on(vm):
    """Gated tab id -> is its FEATURE enabled (regardless of current data)?

    nav_tabs() answers "should the link be live now". This answers "may the
    link exist at all". A placeholder is only honest for a tab that can still
    arrive: rendering one for a DISABLED feature leaks a tab the server will
    never serve, which the unit suite catches as "disabled tab leaked".
    """
    from app.scope.ops import enabled_features
    feats = enabled_features()
    return {"campus": "campus" in feats, "academics": "academics" in feats,
            "fees": "fees" in feats}


def _feature_freshness():
    """app.feature_freshness, imported at call time.

    Module-level would be a cycle: feature_freshness imports app.metrics, and
    app.views.dashboard is loaded from the facade. The architecture gate
    treats function-body imports as deferred edges.
    """
    from .. import feature_freshness as ff
    return ff


def _record_served(row, data):
    """One observation per feature for what panel_data() served this render.

    Reads only what the render already read: the users row (portal columns,
    their per-feature clocks and scope_json), the parsed attendance, and the
    timetable group's own stamp. No extra query, no network, and every
    freshness comes from a clock the durable payload actually carries.

    `last_fetch` is deliberately NOT a clock here: it is the sync's commit
    time, so a sync that kept stored marks would green them. The attendance
    `period` is not one either - it is the portal's REPORTING period (which
    month those hours cover), not when we fetched them.
    """
    from .. import feature_freshness as ff
    scope_blob = _jload(row["scope_json"] if row else None, {})
    clocks = _jload(row["feature_clocks_json"] if row else None, {})
    # attendance: the portal column is the served source; SCOPE's hourwise
    # detail is a separate section, not a replacement.
    ff.record("attendance",
              ff.label(ff.clock(clocks, "attendance_json"), ff.ATTENDANCE_TTL_S)
              if data.get("courses") else "missing")
    # marks: portal wins whenever it has rows; SCOPE only when it has none
    if _jload(row["marks_json"] if row else None, []):
        ff.record("marks", ff.label(ff.clock(clocks, "marks_json"), ff.MARKS_TTL_S))
    else:
        from .marks import scope_marks_freshness
        ff.record("marks", scope_marks_freshness(scope_blob), source="scope")
    # timetable: the group's official grid, SCOPE only when the portal has none.
    # The backup renders from getTimetableGrid alone (the legend is an optional
    # name lookup), so the grid is the only op that gates the label.
    gk = _group_key(_jload(row["personal_details_json"] if row else None, {})) if row else None
    from ..db import tt_fetched_at
    tt_ts = tt_fetched_at(gk) if gk else None
    scope_tt = ff.op_ts(scope_blob, ("getTimetableGrid",))
    if tt_ts:
        ff.record("timetable", ff.label(tt_ts, ff.TIMETABLE_TTL_S))
    elif scope_tt:
        ff.record("timetable", ff.label(scope_tt, ff.TIMETABLE_TTL_S), source="scope")
    else:
        ff.record("timetable", "missing")


def presentation(vm):
    """Render one panel from panel_data()'s view model.

    The page-only tail: the hourwise section, the Absences-vs-hourwise choice
    for `monthly`, the two background kicks, the per-panel template name and
    the P3.1 404 gate. /api/<panel> (app/blueprints/panels.py) does NOT go
    through this — it serves `vm["data"]`, the same numbers without them.

    `monthly` stays the complete list in `vm`; only the render sees the
    choice. No panel template reads `monthly` without `hourwise` (/attendance
    branches on `hourwise` first), so moving that choice here is what keeps
    this split behaviour-neutral: keeping it inside panel_data would have
    made an hourwise user whose grid came back empty silently lose the
    Absences card.
    """
    netid = vm["netid"]
    ff = _feature_freshness()
    # The reminder card's server-known state. Imported here, not at module top:
    # app.routes_push imports the app facade, which imports this module.
    from ..routes_push import push_ssr_state as _push_ssr_state
    # scope-filled copy of personal (portal values win, scope gaps only); the
    # profile widget's avatar is rendered in the browser from the netid and is
    # not part of this merge. Read once: the template and the settings island
    # must paint the same keys.
    personal = merge_personal(vm["personal_data"], vm["scope_fields"])
    group_key, monthly = vm["group_key"], vm["monthly"]
    hourwise = vm["hourwise"]
    monthly_abs = [] if hourwise else monthly
    # an authenticated visit that finds the SCOPE blob missing/stale starts
    # the background sync — the surfaces fill in on the next reload
    _scope_sync_kick_if_stale(netid)
    # portal data has no background refresher of its own: without this a
    # dashboard opened the next morning shows yesterday's numbers until
    # someone presses sync. No-op inside AUTO_SYNC_STALE_S, and off when
    # the knob is 0.
    auto_sync_kick_if_stale(netid)
    # Each route renders only its own panel: "/" -> home.html, everything else
    # -> <panel>.html. (The old 1,060-line 9-panel dashboard.html is gone: it was
    # never routed after P3.1 and only existed as a duplication.)
    tpl = "home.html" if vm["panel"] == "dashboard" else f"{vm['panel']}.html"
    # P3.1: every panel template wraps its <main> content in a {% if %} on its
    # own data, so with no data the route would serve 200 + page chrome + an
    # empty <main>. The nav entry is hidden in that same case, so nobody can
    # arrive here by clicking — only a stale bookmark or a push deep link — and
    # a URL that renders nothing is a broken link, not a page: 404 (all four
    # gated routes alike). /attendance's hourwise/marks/exams sections have
    # independent fallbacks, so it is not gated this way.
    #
    # ONE predicate, page and API alike — see panel_has_data(). The "sync still
    # owed" half exists because a first sign-in reaches a gated route before the
    # background SCOPE fetch has run: 404ing there is a blank screen on a link
    # the user just clicked, and /api/<panel> must agree or the page and its
    # data disagree about whether the panel exists.
    if not panel_has_data(vm):
        abort(404)
    return render_template(
        tpl, netid=netid, courses=vm["courses"], monthly=monthly_abs,
        hourwise=hourwise,
        days_left_90=next((c["days_left_90"] for c in vm["courses"] if c["days_left_90"] is not None), None),
        stop=next((c["stop"] for c in vm["courses"] if c["stop"] is not None), None),
        days_left_exam=next((c["days_left_exam"] for c in vm["courses"] if c["days_left_exam"] is not None), None),
        last=vm["last"], last_epoch=vm["last_epoch"], hours_old=vm["hours_old"],
        has_budgets=vm["has_budgets"],
        # P4.1: the sync caption is progressive enhancement — the server paints
        # exactly what the island would (same bucket table), so first paint is
        # correct with JS blocked and hydration is a no-op repaint.
        sync_age_text=_sync_age_caption(vm["last_epoch"]),
        sync_age_props="" if vm.get("is_shell") else _sync_age_props(vm["last_epoch"], vm["last"]),
        # P6.1: the attendance meters hydrate from this inert block. The rows
        # below it are already server-painted, so the block is the ONLY thing
        # that needs JS; with it blocked the page is unchanged.
        attendance_props=_shell_off(vm, _attendance_block(vm["courses"])),
        att_nudge=_att_nudge, att_pole=_att_pole, att_label=_att_label,
        # P6.3: the marks cards hydrate from this inert block. The cards below
        # are already server-painted, so the block is the ONLY thing that
        # needs JS; with it blocked the page is unchanged.
        marks_props=_shell_off(vm, _marks_block(vm["marks_view"])),
        student_name=vm["student_name"], dash=vm["dash"], marks=vm["marks_view"],
        marks_summary=vm["marks_summary"], marks_backup=vm.get("marks_backup", False),
        academics=vm["academics"],
        fees=vm["fees"],
        academics_props=_shell_off(vm, academics_island.block(academics_island.props(vm["academics"]))
        if vm["academics"] else ""),
        fees_props=_shell_off(vm, fees_island.block(fees_island.props(vm["fees"])) if vm["fees"] else ""),
        exams=vm["exams"], faculty=vm["faculty_view"], fb_plan=vm["fb_plan"],
        # card/widget engine: layout registry + derived widget data (route-side
        # joins — partials consume flat dicts only)
        layout=vm["layout"], widget_specs=WIDGETS,
        ticker=_today_ticker(vm["group_key"], vm["exams"]), budgets=vm["wctx"]["budgets"],
        teach_groups=vm["wctx"]["teach_groups"],
        version=APP_VERSION,
        timetable=timetable_html(vm["group_key"], vm["attendance"], vm["exams"],
                                 vm.get("scope")),
        tt_fetched_at=_tt_fetched_at(vm["group_key"]),
        tt_editor_enabled=_tt_editor_enabled(),
        # scope-filled copy of personal (portal values win, scope gaps only);
        # the profile widget's avatar is rendered in the browser from the netid
        personal=personal,
        settings_props=_shell_off(vm, settings_island.block(settings_island.props(personal))),
        # P6.8: the reminder state the server already knows, so the card is not
        # stuck on "Loading…" with JS blocked (push.js repaints the same text).
        push_state=_push_ssr_state(netid),
        campus=vm["campus"],
        helper=vm.get("helper"),
        directory=vm.get("directory"),
        nav_on=nav_on(vm),
        campus_props=_shell_off(vm, campus_island.block(campus_island.props(vm["campus"]))),
        # P7.1: whose IndexedDB rows this page may read. See layout.session_netid.
        data_netid=session_netid(netid),
        # P6.2: the widgets' own inputs, serialised unchanged for the island.
        # Built from the SAME locals the partials read — see
        # dashboard_island_payload(), which /api/dashboard also serves.
        dashboard_island_props=_island_block(dashboard_island_payload(vm, netid)),
        scope_sync_state=_scope_sync_state(netid),
        # E4: the auto-sync must not fire /api/refresh on an account whose
        # stored creds cannot decrypt — the 401 is unavoidable and the browser
        # logs it. web/src/data/background.ts reads this before its background
        # autoRefreshIfStale().
        can_sync=_creds_usable(netid))


def panel_data(netid, active_panel="dashboard", shell_mode=False):
    """The dashboard view model for `netid`: what every panel shows, as data.

    ONE computation, two consumers — presentation() renders templates from it
    and the /api/<panel> endpoints serve a slice of it as JSON, so the page and
    the offline store cannot disagree.

    EXCLUDED on purpose: everything that is already-rendered HTML or a UI flag
    rather than a value, plus `layout`/`widget_specs` (the card registry):
      * timetable  — timetable_html() output. Consumers get `schedule` instead,
                     the structured {day: {period: {code, name, location,
                     attendance}}} grid the HTML is drawn from, attendance
                     join already applied. Storing HTML in IndexedDB is the
                     coupling the rewrite exists to remove.
      * layout, widget_specs  — LAYOUT/WIDGETS presentation registry.
      * version, tt_editor_enabled — UI flags.
      * sync captions — derived from last_epoch, which IS included, so a
                     consumer formats its own relative time.
    Display strings that the page prints verbatim (`pct_disp`, `due_disp`,
    `days_left_90`, `fill`, ...) stay IN: they are the same numbers the page
    shows and the offline copy wants them for parity; they cost nothing.
    """
    row = user_dashboard(netid)
    data = _jload(row["attendance_json"] if row else None,
                  {"courses": [], "monthly": [], "period": None, "daily_absent": {}})
    last_epoch = row["last_fetch"] if row and row["last_fetch"] else 0
    last = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(last_epoch)) if last_epoch else "never"

    # What this render actually serves, per feature. Recorded here because this
    # is the ONE function where the portal-vs-SCOPE decision is made (the page
    # and the /api/<panel> feeds both read this model). The shell blanks the
    # model (sheet is_shell), so it is skipped: it served no data.
    if not (row is None and not netid) and not shell_mode:
        _record_served(row, data)

    hours_old = int((time.time() - last_epoch) / 3600) if last_epoch else None
    # CL / CLASS IN CHARGE is kept: it is real portal attendance — its hours
    # are in the portal's own Total row (7 subjects 289 + CL 5 = 294) and
    # students asked to see it (Oct 2026). w=0 (absent from the timetable)
    # keeps it out of the Estimates budgets automatically.
    courses = sorted((_course_view(x) for x in data.get("courses", [])), key=lambda c: c["pct"])  # risk-first: lowest % first
    # Absences card: one structure per month — the monthly attendance bar with
    # that month's absence chips directly under it (absence rows join by the
    # same normalized label _absences_view produces).
    abs_by_label = {g["label"]: g["rows"] for g in _absences_view(data.get("daily_absent", {}))}
    monthly = []
    for m in data.get("monthly", []):
        v = _month_view(m)
        label = _title_case(str(m.get("month", "")).replace(" / ", " "))
        v["label"] = label
        v["abs_rows"] = abs_by_label.pop(label, [])
        monthly.append(v)
    for label, rows in abs_by_label.items():  # degrade: drill-down months with no cumulative row
        # pct None = chip-only block (template skips the bar entirely — a
        # fallback month must never render as a numeric 0% / fake red bar,
        # DESIGN §4.15; a junk daily_absent key lands here as label+chips too)
        monthly.append({"month": label, "label": label, "pct": None, "abs_rows": rows})

    # Extract student name from personal details
    personal_data = _jload(row["personal_details_json"] if row else None, {})
    # SCOPE profile enrichment (slug `profile`) — gate-first: feature off or
    # no stored scope data -> {} and the Settings template is today's input
    # unchanged. personal_data itself stays the portal's dict (it feeds the
    # timetable group key / marks class key); only the rendered copy is
    # merged, scope filling gaps, portal values winning (app/views/profile.py).
    _scope_fields = scope_profile(_jload(row["scope_json"] if row else None, {}))
    student_name = personal_data.get("Student Name", "").title()

    # Marks: server-rendered (tab + dashboard widget). Re-synced hot data.
    marks_raw = _jload(row["marks_json"] if row else None, [])
    # Portal-down fallback: /marks keeps painting from the stored SCOPE copy.
    # Portal data always wins; this branch fires only when the scrape left
    # marks_json empty (the R1 failure mode) and a SCOPE blob exists.
    scope_blob = _jload(row["scope_json"] if row else None, {})
    marks_backup = False
    if not marks_raw:
        fallback = _scope_marks(scope_blob)
        if fallback:
            marks_raw, marks_backup = fallback, True
    marks_view = _marks_view(marks_raw,
                             _load_component_tags(_class_key(personal_data, netid), marks_raw))
    marks_summary = _marks_summary(marks_raw)

    # Academics tab (SCOPE): stored cold blob only — no network on the render
    # path. None = zero footprint (feature off / no academics ops stored / all
    # sections empty), which is what gates the navbar item, dock item and panel.
    academics = academics_view(user_scope_data(netid), enabled_features())
    # Fees tab: server-rendered from the cold SCOPE blob (marks-tab pattern;
    # no new DB columns). Feature 'fees' off or no fee/finance rows -> None
    # -> the template renders no navbar item and no panel (empty=hidden,
    # DESIGN §4.12 — same self-hide rule as empty cards).
    srow = user_scope_data(netid)
    pfrow = user_portal_fees(netid)
    portal_fees = _jload(pfrow["portal_fees_json"] if pfrow else None, [])
    fees = _fees_view(_jload(srow["scope_json"] if srow else None, {}),
                      enabled_features(),
                      portal_fees=portal_fees)
    if not shell_mode:
        # What the fees tab actually served: a recognized zero-dues page is
        # valid_empty, a gated tab is missing (app/views/fees.fees_freshness).
        from .fees import fees_freshness
        clocks = _jload(row["feature_clocks_json"] if row else None, {})
        _feature_freshness().record(
            "fees",
            fees_freshness(_jload(srow["scope_json"] if srow else None, {}),
                           portal_fees, fees,
                           portal_ts=_feature_freshness().clock(clocks, "portal_fees_json")))

    # End-sem schedule card (official iden=126 table primary, scribe probe as
    # fallback; None -> card hidden). Rows are kept: _exam_stop needs the raw
    # dates for the budget horizon (spec §1.2).
    exam_rows = _jload(row["exam_schedule_json"] if row else None, [])
    exams = _exams_view(exam_rows)

    # Faculty map card (harvested from whichever feedback form is open; {} -> hidden).
    # Keyed by subject NAME — the feedback form carries no subject codes.
    faculty_map = _jload(row["faculty_map_json"] if row else None, {})
    faculty_view = _faculty_view(faculty_map, data.get("courses", []))
    # Preview of what the opt-in fill would submit (same builder as the endpoint).
    # ARCHIVED while the portal's feedback window is closed (fb_open=0 — now
    # learned by EVERY sync's probe, not just the daily cold one, plus the
    # fill endpoint's portal-confirmed self-heal): empty plan -> the CTA and
    # the modal both vanish (empty=hidden, DESIGN §4.12) and come back
    # automatically on the next sync that finds the window open again. The
    # Teachers list itself is historical data and stays.
    fb_open = row["fb_open"] if row and row["fb_open"] is not None else 1
    fb_plan = _fb_plan(faculty_map) if fb_open else []

    # Dashboard home tab: profile + today/week brief
    group_key = _group_key(personal_data) if personal_data else None
    # Attendance budgets (spec §3): w is gid-scoped to THIS user; stop is one global
    # horizon shared by every subject (min parsed exam date − 1, §0/R6).
    weekly = _weekly_slots(group_key)
    today = date.today()
    for c in courses:
        c["w"] = weekly.get(c["code"], 0)
        c.update(_attendance_budgets(c["attended"], c["max_hours"], c["w"],
                                     data.get("period"), exam_rows, today))
    # no timetable -> no budgets anywhere -> the Estimates card would render
    # header-only (empty-state rule DESIGN §8); hide the whole block instead
    has_budgets = any(c.get("m90") is not None or c.get("m_end") is not None for c in courses)
    attendance = _attendance_index(courses)  # spec §4 join — consumed by timetable_html
    # Detailed attendance (SCOPE hourwise × timetable): replaces the Absences
    # card when the feature, the group's timetable and the stored hour rows
    # are all present; otherwise the Absences card renders exactly as on main.
    # Data, not presentation: /api/attendance serves it too. Computed HERE,
    # after courses (hourwise_view joins the course objects), and kept ahead
    # of `dash` only because that is where it always was.
    hourwise = _hourwise_section(netid, group_key, monthly)
    dash = {
        # institute mail is NetID@srmist.edu.in (the portal login page states
        # it verbatim) — the personal Gmail from the profile is NOT shown here
        "email": f"{netid}@srmist.edu.in",
        "reg_no": personal_data.get("Register No.", ""),
        "today": _today_brief(group_key),
        "week": _week_updates(data.get("daily_absent", {})),
        "absent_today": any(
            r.get("date") == datetime.now().strftime("%d-%m-%Y")
            for rows in (data.get("daily_absent") or {}).values() for r in rows),
    }
    # week widget's second block: components the portal entered this Mon–Sun
    dash["week"]["marks"] = _week_marks(marks_raw)

    # card/widget engine: layout registry + derived widget data (route-side
    # joins — partials consume flat dicts only). Cards whose `when` context
    # vars are ALL empty are dropped here so no orphan shell renders.
    _wctx = {"marks_summary": marks_summary, "exams": exams,
             "budgets": _budget_rows(courses),
             "teach_groups": _teacher_groups(faculty_view)}
    layout = [c for c in LAYOUT
              if not c.get("when") or any(_wctx.get(n) for n in c["when"])]
    # Campus tab: shape-driven SCOPE cards off the same row (scope_json).
    # Each card builds ONLY when its feature slug is on and it has rows, so
    # every card self-hides — and with none left the tab is never registered
    # (alive-empty = no UI, never an error). Scope toggles are a request-time
    # knob, so the feature set is read per request like every other gate.
    campus = campus_view(_jload(row["scope_json"] if row else None, {}),
                         enabled_features())
    # Helper tab: only its own route pays for the model (cache reads are cheap,
    # but no other panel renders it).
    helper = (helper_view(netid, group_key, personal_data, request.args)
              if active_panel == "helper" else None)
    # Faculty tab: the SHARED directory, not per-student portal data. Built only
    # on its own route — the model runs a search index refresh, and every other
    # panel should not pay for it. Key `directory` because `faculty` is already
    # the dashboard's teachers card (`faculty_view` below).
    directory = (faculty_tab_view(netid, request.args, faculty_map)
                 if active_panel == "faculty" else None)
    return dict(
        # ── panels the API serves (app/blueprints/panels.py) ──
        courses=courses,          # /api/attendance: code, pct, budgets, tints
        monthly=monthly,          # /api/attendance: month bars + absence chips
        hourwise=hourwise,        # /api/attendance: detailed grid (None = feature off)
        fees=fees,                # /api/fees: None when gated (one rule)
        campus=campus,            # /api/campus: {"show", "cards"}
        academics=academics,      # /api/academics: {"cgpa", "courses"} or None
        schedule=_schedule(group_key, attendance),  # timetable AS DATA, not HTML
        # ── the rest of the page model (home/marks/timetable/settings) ──
        netid=netid, panel=active_panel, data=data, personal_data=personal_data,
        scope_fields=_scope_fields, student_name=student_name,
        marks_view=marks_view, marks_summary=marks_summary, exams=exams,
        marks_backup=marks_backup, scope=scope_blob,
        faculty_view=faculty_view, fb_plan=fb_plan, group_key=group_key,
        attendance=attendance, has_budgets=has_budgets, dash=dash,
        layout=layout, wctx=_wctx, last=last, last_epoch=last_epoch,
        hours_old=hours_old, helper=helper, directory=directory,
    )


def _schedule(group_key, attendance):
    """The timetable tab's grid as DATA — what timetable_html renders from.

    {day: {period: {code, name, location, attendance}}} with the spec §4
    attendance join already applied (a joined course dict or None for "no
    data"). This is the JSON-side counterpart of timetable= (an escaped HTML
    string): the API needs values, not markup. Empty dict = no timetable.
    """
    gid = group_id(group_key) if group_key else None
    if gid is None:
        return {}
    custom_codes = {r[0] for r in group_subjects(gid) if r[3] and r[0]} if attendance else set()
    out = {}
    for r in group_slots(gid):
        out.setdefault(r[0], {})[r[1]] = {
            "code": r[2] or "", "name": r[3] or "", "location": r[4] or "",
            # the ROW rule of timetable_html (audit 2026-09-27): a custom subject
            # never joins; otherwise code-exact, then normalized name.
            "attendance": _join_attendance(attendance, custom_codes, r[2] or "", r[3] or ""),
        }
    return out


# ── P3.1: one document -> nine real routes ───────────────────────────────
# Each panel is its own URL; every route runs the SAME view model (index()
# computes the data once) but renders a per-route template containing only that
# panel. index keeps endpoint `index` (Flask pins it on __name__). The eight
# wrappers below are bare per-panel endpoints; they exist as real `def`s so
# __name__ == the endpoint name (FlatBlueprint derives endpoint from __name__).
def attendance():
    return index("attendance")


def timetable():
    return index("timetable")


def marks():
    return index("marks")


def campus():
    return index("campus")


def academics():
    return index("academics")


def fees():
    return index("fees")


def helper():
    return index("helper")


def faculty():
    return index("faculty")


def settings():
    return index("settings")
# end P3.1


def _load_component_tags(class_key, marks):
    """Confirmed IE tags for this class's components -> {(code, name): row}.
    Keys carry no netid on purpose: one student's confirmation applies to the
    whole class (and is later reused by the GPA predictor)."""
    wanted = {f"{class_key}|{s.get('code', '')}|{c.get('name', '')}":
              (s.get("code", ""), c.get("name", ""))
              for s in marks for c in s.get("components", [])}
    if not wanted:
        return {}
    rows = component_tags(wanted)
    return {wanted[r[0]]: {"role": r[1], "raw_max": r[2], "scaled_max": r[3]} for r in rows}


def _week_marks(marks):
    """Week widget: components whose portal 'Entered on' falls in the current
    Mon–Sun week (IST server date) — `code · name · date` rows, newest first.
    The week column's second job: what got ADDED this week, next to what got
    missed. Empty list = the block stays hidden (empty=hidden, DESIGN §8)."""
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    out = []
    for m in marks or []:
        for cpt in m.get("components", []):
            try:
                d = datetime.strptime(cpt.get("entered", "") or "", "%d/%b/%Y").date()
            except (ValueError, TypeError):
                continue
            if monday <= d <= today:
                out.append({"code": m.get("code", ""), "name": cpt.get("name", ""),
                            "_d": d, "date": d.strftime("%d %b")})
    out.sort(key=lambda r: r["_d"], reverse=True)
    for r in out:
        del r["_d"]
    return out

def _exams_view(rows):
    """Dashboard card: end-sem rows sorted by real date + countdown.
    None when empty (card hidden)."""
    if not rows:
        return None
    def ts(r):
        try:
            return datetime.strptime(r.get("date", ""), "%d-%m-%Y")
        except ValueError:
            return datetime.max
    rows = sorted(rows, key=ts)
    for r in rows:  # display fields; junk dates fall back to the raw value
        try:
            d = datetime.strptime(r.get("date", ""), "%d-%m-%Y")
        except ValueError:
            d = None
        r["short"] = d.strftime("%d %b") if d else r.get("date", "")
        r["day"] = str(d.day) if d else r.get("date", "")[:2]
        r["dow"] = d.strftime("%a") if d else ""
        # portal returns ALL-CAPS names; shouty when wrapped on a narrow screen
        r["name_disp"] = " ".join(w.capitalize() for w in r.get("name", "").split())
        # portal codes: students know AN/FN natively — show them as-is
        r["session_disp"] = r.get("session", "")
    first = ts(rows[0])
    last = ts(rows[-1])
    days = (first.date() - datetime.now().date()).days
    if (first.year, first.month) == (last.year, last.month):
        label = first.strftime("%b %Y")
    elif first.year == last.year:
        label = first.strftime("%b") + "\u2013" + last.strftime("%b %Y")
    else:
        label = first.strftime("%b %Y") + "\u2013" + last.strftime("%b %Y")
    # Source badge: rows from the official 126 table carry a clock "slot";
    # scribe-leak rows don't. Mixed view = official dates + scribe estimates.
    n_official = sum(1 for r in rows if r.get("slot"))
    source = ("Official" if n_official == len(rows)
              else "Official + est." if n_official else "Estimated")
    return {"rows": rows, "label": label, "days_until": days, "source": source}



def _faculty_view(faculty_map, courses):
    """Stored faculty map + scraped courses -> sorted card rows.
    {} / no staff entries -> [] (card hidden). Joins the feedback form's
    subject NAME to the scraped course CODE via whitespace-normalised match.

    Course rows come from attendance_json, whose real shape is `description`
    (seen live Oct 8 2026: KeyError 'name' 500'd every dashboard); `name` is
    the test-seed shape — accept both."""
    _by_name = {" ".join((c.get("name") or c.get("description") or "").split()).upper():
                c.get("code", "") for c in courses}
    out = []
    for name, entry in faculty_map.items():
        staff = [(sid, " ".join(nm.split("-")[0].split()).title(),
                  (nm.split("-")[1].strip() if "-" in nm else ""))
                 for sid, nm in (entry.get("staff") or [])]
        # the harvester's Unknown placeholder (portal listed no staff) is not a person
        if not staff or all(sid == "0" for sid, _n, _k in staff):
            continue
        code = _by_name.get(" ".join(name.split()).upper(), "")
        out.append({"code": code, "name": name.title(), "raw": name, "staff": staff,
                    # window-global question ids learned by the harvester; the
                    # live form renders none once a subject is fully registered
                    "qids": entry.get("qids", "")})
    out.sort(key=lambda x: x["name"])
    return out


def _hourwise_data(netid, group_key):
    """SCOPE hour rows + the join inputs for this user, or None when ANY leg
    is missing — feature 'hourwise' in SCOPE_FEATURES, a group with slots,
    and a non-empty getHourwiseAttendance — so a missing leg leaves today's
    Absences card untouched (zero regression by construction). Nothing
    cached: scope_json may be hours old, it is history and still renders.
    """
    if "hourwise" not in enabled_features() or not group_key:
        return None
    gid = group_id(group_key)
    slots = day_slots(group_key)
    if gid is None or not slots:
        return None
    row = user_scope_data(netid)
    try:
        stored = json.loads(row["scope_json"] or "{}") if row else {}
    except (ValueError, TypeError):
        stored = {}
    hw = stored.get("getHourwiseAttendance") or {} if isinstance(stored, dict) else {}
    rows = hw.get("data") if isinstance(hw, dict) else None
    if not isinstance(rows, list) or not rows:
        return None
    # custom subjects keep the state but lose the name (join spec: never invent)
    custom = {r[0] for r in group_subjects(gid) if r[3] and r[0]}
    ts = hw.get("ts") if isinstance(hw, dict) else None
    ts = int(ts) if isinstance(ts, (int, float)) and ts else 0
    return rows, slots, custom, ts, \
        (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)) if ts else "never")


def _hourwise_section(netid, group_key, monthly):
    """The Detailed attendance section's context, or None to keep the Absences
    card. Month rows follow the portal's own monthly list (its `MMM / YYYY`
    label, its bar %), and a month only SCOPE knows about still renders."""
    hw = _hourwise_data(netid, group_key)
    if not hw:
        return None
    rows_hw, slots_hw, custom_hw, ts_hw, full_hw = hw
    grid = hourwise_view(rows_hw, slots_hw, custom_hw,
                         {m["label"]: m for m in monthly})
    if not grid["months"]:
        return None
    grid["ts"] = ts_hw
    grid["full"] = full_hw
    return grid
