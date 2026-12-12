"""Faculty tab view model: the shared directory, its search, and one profile.

Two modes on one route, same as the Helper tab: `?q=`/`?dept=` browse, `?p=`
(bare) opens one person. The server paints both, so the tab works with
JavaScript off, a shared link opens the same profile, and Back does not fight
a client store.

Nothing here talks to the network: the mirror in `faculty` is refreshed by
`app.faculty.refresh` in a background thread, and a fresh install simply
renders the "not fetched yet" state.
"""
import json
import time

from ..db import db, transaction
from ..faculty import contract, refresh, search, store

HONORIFICS = ("dr", "dr.", "mr", "mr.", "mrs", "mrs.", "ms", "ms.", "prof",
              "prof.", "professor", "shri", "smt", "er", "er.")


def initials(name):
    """'Dr. Priyanka Gupta' -> 'PG'. Same rule the dashboard teachers card uses."""
    toks = [t for t in (name or "").split() if t.lower() not in HONORIFICS]
    return "".join(t[0] for t in toks[:2]).upper() or "?"


def _age(epoch):
    d = int(time.time()) - int(epoch or 0)
    if d < 90:
        return "just now"
    if d < 3600:
        return f"{d // 60}m ago"
    if d < 86400:
        return f"{d // 3600}h ago"
    return f"{d // 86400}d ago"


def _row(r, labels):
    """One list row: what a student scans for (name, where, how to reach them)."""
    return {
        "key": store.url_key(r),
        "name": r["name"],
        "initials": initials(r["name"]),
        "designation": r["designation"],
        "dept": labels.get(r["department_code"]) or (r["department_code"] or "").upper(),
        "dept_code": r["department_code"],
        "email": r["official_email"],
        "phone": r["phone"],
        "photo": r["profile_photo"],
        "present": bool(r["srmup_present"]),
    }


def _staff_names(faculty_map):
    """Teacher names out of the mid-sem feedback map: `[[staff_id, 'Name-Mode']]`.

    The portal suffixes the mode on the name (`X-Theory`); the id is the
    portal's own staff id, not the srmup employee_id, so it cannot be joined —
    the name is the only bridge and it is why the match is fuzzy.
    """
    out = []
    for entry in (faculty_map or {}).values():
        for _sid, raw in (entry.get("staff") or []):
            name = (raw or "").split("-")[0].strip()
            if name and name.lower() != "unknown":
                out.append(name)
    return out


def _your_teachers(conn, index, labels, faculty_map):
    seen, out = set(), []
    for name in _staff_names(faculty_map):
        hits = search.query(index, name, limit=1)
        if not hits or hits[0].get("score", 0) < 200:
            continue                    # a guess below the prefix tier is not a match
        r = hits[0]
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append(_row(r, labels))
    return out


def _profile(conn, r, netid):
    """The detail model for one person, including everything students filled in."""
    try:
        prof = json.loads(r["profile_json"] or "{}")
    except (ValueError, TypeError):
        prof = {}
    rooms = store.rooms(conn, r["id"])
    now, old = store.split_taught(store.taught(conn, r["id"]))
    links = prof.get("links") or {}
    about = prof.get("about") or {}
    edu = prof.get("education") or {}
    research = prof.get("research") or {}
    return {
        "key": store.url_key(r),
        "name": r["name"],
        "initials": initials(r["name"]),
        "designation": r["designation"],
        "department": (r["department"] or "").replace("Department of ", "").strip(),
        "dept_code": r["department_code"],
        "employee_id": r["employee_id"],
        "email": r["official_email"],
        "phone": r["phone"],
        "photo": r["profile_photo"],
        "srmup_url": r["detail_url"] or (
            f"https://www.srmup.in/faculty/{r['slug']}" if r["slug"] else ""),
        "present": bool(r["srmup_present"]),
        "gone_since": _age(r["srmup_gone_since"]) if r["srmup_gone_since"] else "",
        "seen": _age(r["last_seen"]),
        "profile_age": _age(r["profile_fetched_at"]) if r["profile_fetched_at"] else "",
        "about": contract.usable_summary(about.get("summary")),
        "experience": about.get("teaching_experience") or about.get("total_experience") or "",
        "degrees": edu.get("degrees") or [],
        "highest": edu.get("highest_qualification") or "",
        "areas": research.get("areas") or ([research["area"]] if research.get("area") else []),
        "publications": prof.get("publications") or [],
        "achievements": prof.get("achievements") or [],
        "links": [(k.replace("_", " ").title(), v) for k, v in links.items()
                  if isinstance(v, str) and v.startswith("http")],
        "rooms": rooms,
        "taught_now": now,
        "taught_old": old,
        "my_room": store.room_for_netid(conn, r["id"], netid),
        "history": [{**h, "when": _age(h["observed_at"])}
                    for h in store.history(conn, r["id"], limit=25)],
        "has_profile": bool(prof),
    }


def faculty_view(netid, args, faculty_map):
    """The whole tab model. Only built for the faculty panel (see panel_data)."""
    conn = db()
    # A weekly-ish sweep keeps the mirror current; it runs in a daemon thread so
    # the page never waits on srmup (same contract as auto_sync_kick_if_stale).
    refresh.kick_if_stale(conn)
    q = (args.get("q") or "").strip()[:80]
    dept = contract.normalize_dept_code(args.get("dept") or "")
    key = (args.get("p") or "").strip()[:80]
    labels = store.labels(conn)
    stats = store.stats(conn)
    vm = {"q": q, "dept": dept, "stats": stats, "pending": stats["total"] == 0,
          "saved": (args.get("saved") or "")[:10],
          "selected": None, "results": None, "teachers": [], "viewed": [],
          "departments": [{"code": d["department_code"],
                           "label": labels.get(d["department_code"], d["department_code"].upper()),
                           "n": d["n"]} for d in store.dept_counts(conn)]}
    if key:
        row = store.get(conn, key)
        if row:
            with transaction():          # the view counter is a real write
                store.bump_view(conn, row["id"])
            vm["selected"] = _profile(conn, row, netid)
        return vm
    index = search.refresh(conn)
    if q:
        hits = search.query(index, q, limit=40)
        vm["results"] = [_row(r, labels) for r in hits]
        vm["total_matches"] = len(hits)
        if not hits:
            # never a dead end: the typo net gave up, so offer the names that at
            # least start where the query starts rather than an empty page
            head = (q[0] if q else "").lower()
            near = [r for r in store.index_rows(conn)
                    if r["srmup_present"] and (not head or r["name_norm"].startswith(head))]
            vm["suggestions"] = [_row(r, labels) for r in near[:6]]
        return vm
    if dept:
        vm["results"] = [_row(r, labels) for r in store.index_rows(conn)
                         if r["department_code"] == dept and r["srmup_present"]]
        vm["total_matches"] = len(vm["results"])
        vm["dept_label"] = labels.get(dept, dept.upper())
        return vm
    vm["teachers"] = _your_teachers(conn, index, labels, faculty_map)
    vm["viewed"] = [_row(r, labels) for r in store.top_viewed(conn, limit=6)]
    return vm
