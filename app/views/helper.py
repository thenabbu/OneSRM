"""Helper tab view model: the study-resource browser.

Reads only the shared helper_cache (through app.helper.service) plus the
signed-in student's timetable subjects. Never talks to the network on the
request path: a missing payload renders as "pending" and the service fills it
in a daemon thread; helper.js reloads when it is ready.

The two sources render through ONE shape (sources -> groups -> items), so a
broken adapter only changes its own section (DESIGN empty/error states), never
the page wiring.
"""
import re
import time
from urllib.parse import urlencode

from ..db import group_id, group_subjects
from ..helper import service
from ..helper.base import title_case as _title
from ..portal.parsers.common import _semester_int

SOURCE_LABELS = {"dspace": "DSpace question papers", "thehelpers": "THE HELPER"}
CARD_LABELS = {"papers": "Question papers", "pyqs": "Previous year papers",
               "notes": "Notes", "examStrategies": "Exam strategies"}
_CODE_RE = re.compile(r"^[0-9]{2}[A-Z]{3}[0-9]{3}[A-Z]?$")


def _age(epoch):
    """'just now' / '5m ago' / '3h ago' / '2d ago' — same buckets as the sync caption."""
    try:
        d = int(time.time()) - int(epoch or 0)
    except (TypeError, ValueError):
        return ""
    if d < 0:
        return "just now"
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{d // 60}m ago"
    if d < 86400:
        return f"{d // 3600}h ago"
    return f"{d // 86400}d ago"


def _href(subject):
    """Detail URL carrying everything the resolver needs, nothing more."""
    q = {"subject": subject.get("code") or subject.get("name") or ""}
    if subject.get("name"):
        q["name"] = subject["name"]
    if subject.get("semester"):
        q["sem"] = subject["semester"]
    return "/helper?" + urlencode(q)


def _entry(entry):
    return {"code": entry.get("code") or "", "name": entry.get("name") or "",
            "semester": entry.get("semester"), "href": entry.get("href") or ""}


def _counts(subject, kick=False):
    """(ready, stats) from whatever is cached — never triggers a fetch here."""
    payloads = service.subject_payloads(subject, kick=kick)
    ready = all((p.get("status") or "pending") != "pending" for p in payloads)
    by = {}
    for p in payloads:
        n = sum(len(g.get("items") or []) for g in (p.get("groups") or []))
        if n:
            by[p.get("source")] = n
    if not ready:
        return False, ""
    bits = []
    if by.get("dspace"):
        n = by["dspace"]
        bits.append(f"{n} paper" + ("s" if n != 1 else ""))
    if by.get("thehelpers"):
        n = by["thehelpers"]
        bits.append(f"{n} file" + ("s" if n != 1 else ""))
    return True, " \u00b7 ".join(bits)


def _subjects(group_key, semester):
    """The student's current-semester subjects, with a cached-count stat each.

    The portal publishes the WHOLE curriculum for a group — 23 subjects for a
    7-subject semester — and `timetable_subjects.credits` carries each row's
    semester number (measured: 1/2/3, not credits). Keep the current semester
    plus anything the student added by hand (is_custom / credits 0).
    """
    gid = group_id(group_key) if group_key else None
    if gid is None:
        return []
    out = []
    for code, name, credits, is_custom in group_subjects(gid):
        if semester and not is_custom and credits not in (0, semester):
            continue
        code, name = (code or "").strip(), (name or "").strip()
        if not (code or name):
            continue
        subject = {"code": code, "name": name, "semester": semester, "href": None}
        entry = service.find_subject(code=code, name=name, semester=semester)
        if entry:
            subject["href"] = entry.get("href")
        ready, stats = _counts(subject)
        out.append({"code": code, "name": name, "display": _title(name), "href": _href(subject),
                    "ready": ready, "stats": stats})
    return out


def _resolve(args):
    """Query params -> a subject dict, catalog-corrected when the entry is known."""
    ident = (args.get("subject") or "").strip()[:120]
    if not ident:
        return None
    is_code = bool(_CODE_RE.match(ident.upper()))
    name_arg = (args.get("name") or "").strip()[:160]
    sem_arg = (args.get("sem") or "").strip()
    # int() raises on the 4300-digit limit; a semester is at most two digits.
    sem = int(sem_arg) if sem_arg.isdigit() and len(sem_arg) <= 2 else None
    entry = service.find_subject(code=ident if is_code else "",
                                 name="" if is_code else (name_arg or ident),
                                 semester=sem)
    code = (entry or {}).get("code") or (ident.upper() if is_code else "")
    name = (entry or {}).get("name") or name_arg or ("" if code else ident)
    semester = (entry or {}).get("semester") or sem
    if isinstance(semester, str):        # "electives" is not a semester number
        semester = None
    if not (code or name):
        return None
    return {"code": code, "name": name, "semester": semester,
            "href": (entry or {}).get("href")}


def _selected(subject):
    """The detail view: ONE card per content type, across both sources.

    Four cards at most (papers, PYQs, notes, strategies). Empty ones are
    dropped, so a subject with three sources renders three equal columns and
    the grid centres them. Thehelpers' single-file `syllabus` group becomes a
    header button instead of a card.
    """
    cards = []
    syllabus = None
    base = {"subject": subject.get("code") or "", "name": subject.get("name") or "",
            "sem": subject.get("semester") or ""}
    pending = False
    for payload in service.subject_payloads(subject):
        src = payload.get("source") or ""
        ts = payload.get("fetched_at") or 0
        note = ("updated " + _age(ts)) if ts else ""
        if payload.get("stale"):
            note = (note + " \u00b7 refreshing") if note else "refreshing"
        if payload.get("status") == "pending" or payload.get("stale"):
            pending = True
        for g in payload.get("groups") or []:
            key = g.get("key") or ""
            items = g.get("items") or []
            if key == "syllabus":
                if items and syllabus is None:
                    syllabus = items[0]
                continue
            if not items:
                continue                 # empty card would leave a dead column
            q = urlencode({**base, "src": src, "group": key})
            rows = []
            for n, i in enumerate(items):
                row = dict(i)
                row["go_url"] = f"/helper/go?{q}&i={n}"
                row["save_url"] = f"/helper/save?{q}&i={n}"
                rows.append(row)
            cards.append({
                "key": key,
                "label": CARD_LABELS.get(key, g.get("label") or key),
                "source": SOURCE_LABELS.get(src, src),
                "note": note,
                "items": rows,
                "count": len(rows),
                # a zip of nothing would download a 404 as a file named "zip"
                "direct_count": sum(1 for i in rows if i.get("direct")),
                "zip_url": "/helper/zip?" + q,
            })
    poll = ""
    if pending:
        poll = "/api/helper/subject?" + urlencode(
            {"code": base["subject"], "name": base["name"], "sem": base["sem"]})
    return {**subject, "cards": cards, "cols": min(4, max(1, len(cards))),
            "display_name": _title(subject.get("name")),
            "syllabus_url": (syllabus or {}).get("direct") or (syllabus or {}).get("url") or "",
            "poll_url": poll, "syllabus": syllabus}


def helper_view(netid, group_key, personal_data, args):
    """The whole tab model. Only built for the helper panel (see panel_data)."""
    semester = _semester_int((personal_data or {}).get("Semester", "")) or None
    # Fill the shared cache in the background: catalog first, then this group's
    # subjects. Returns immediately; the page never waits on a source.
    service.kick(netid, group_key)

    catalog_pending = service.catalog_pending()
    q = (args.get("q") or "").strip()[:80]
    hits = service.search(q, limit=20) if q else []
    selected = _resolve(args)
    return {
        "q": q,
        "catalog_pending": catalog_pending,
        "poll_url": "/api/helper/status" if catalog_pending else "",
        "query_hits": [_entry(h) | {"href": _href(h), "display": _title(h.get("name"))}
                       for h in hits],
        "semester": semester,
        "subjects": _subjects(group_key, semester),
        "selected": _selected(selected) if selected else None,
    }
