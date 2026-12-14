"""Helper tab JSON: suggestion search, readiness polling, nothing else.

Separate from the page route on purpose — the page is server-rendered from the
same service layer, and these two endpoints only let the browser (a) type-ahead
against the cached catalog and (b) reload once a background fill has landed.
Contract: 401 JSON for anonymous, never a redirect; Cache-Control: no-store.
"""
import re

from flask import Response, jsonify, redirect, request

from ..app import get_current_user
from ..helper import http, service
from ..views.helper import _resolve
from . import FlatBlueprint

bp = FlatBlueprint("helper", __name__)


def _401():
    return jsonify(ok=False, error="not logged in"), 401


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


def api_helper_search():
    """GET /api/helper/search?q=... -> ranked catalog subjects (never 500s)."""
    if not get_current_user():
        return _401()
    q = (request.args.get("q") or "").strip()[:80]
    if not q:
        return _no_store(jsonify(ok=True, pending=service.catalog() is None, results=[]))
    rows = service.search(q, limit=20)
    return _no_store(jsonify(
        ok=True, pending=service.catalog() is None,
        results=[{"code": r.get("code") or "", "name": r.get("name") or "",
                  "semester": r.get("semester")} for r in rows]))


def api_helper_status():
    """GET /api/helper/status -> {"catalog": bool} for the poll script."""
    if not get_current_user():
        return _401()
    return _no_store(jsonify(ok=True,
                             catalog=service.status(catalog_only=True)["catalog"]))


def api_helper_subject():
    """GET /api/helper/subject?code=&name=&sem= -> {"ready": bool}."""
    if not get_current_user():
        return _401()
    code = (request.args.get("code") or "").strip()[:32]
    name = (request.args.get("name") or "").strip()[:160]
    sem = (request.args.get("sem") or "").strip()
    subject = {"code": code, "name": name,
               "semester": int(sem) if sem.isdigit() and len(sem) <= 2 else None,
               "href": None}
    # kick_stale=False: start a first-ever fetch (e.g. the catalog just landed)
    # but never refresh a failed/stale source on a 2.5 s poll.
    service.subject_payloads(subject, kick=True, kick_stale=False)
    return _no_store(jsonify(ok=True, **service.source_status(subject)))


def _row():
    """The item a go/save request points at: (item, subject) or (None, None)."""
    subject = _resolve(request.args)
    if not subject:
        return None, None
    try:
        index = int(request.args.get("i") or "0")
    except ValueError:
        index = 0
    item = service.item_at(subject, (request.args.get("src") or "").strip(),
                           (request.args.get("group") or "").strip(), index)
    return item, subject


def _dest(item):
    """The real file URL only: a viewer page would stream HTML as a download."""
    return ((item or {}).get("direct") or "").strip()


def _open_dest(item):
    return _dest(item) or ((item or {}).get("url") or "").strip()


def open_helper_file():
    """GET /helper/go?... -> 302 to the file itself.

    A plain redirect: the browser talks to the origin directly, so no bytes and
    nothing stored on our side.
    """
    if not get_current_user():
        return redirect("/login")
    item, _subject = _row()
    dest = _open_dest(item)
    if item is None or not dest:
        return _no_store(Response("Open the subject once so this link resolves.",
                                  status=404, mimetype="text/plain"))
    return _no_store(redirect(dest, code=302))


def save_helper_file():
    """GET /helper/save?... -> the file as an attachment, streamed.

    Cross-origin pages cannot be forced to download from here (neither host
    sends CORS, and DSpace is HTTP-only), so the bytes pass through us in
    chunks and are never written to disk.
    """
    if not get_current_user():
        return redirect("/login")
    item, _subject = _row()
    dest = _dest(item)
    if item is None or not dest:
        return _no_store(Response("Open the subject once so this link resolves.",
                                  status=404, mimetype="text/plain"))
    resp = Response(http.stream(dest), mimetype="application/octet-stream")
    resp.headers["Content-Disposition"] = \
        f'attachment; filename="{service.file_name(item)}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


def download_helper_zip():
    """GET /helper/zip?...&src=&group= -> one card's files as a zip.

    Streamed while it is built, so the archive starts arriving immediately and
    nothing lands on disk. Scope it to one card: a whole subject measured
    ~297 MB, a single card is 1-60 MB.
    """
    if not get_current_user():
        return redirect("/login")
    subject = _resolve(request.args)
    src = (request.args.get("src") or "").strip().lower()
    src = src if src in service.SOURCES else None
    group = (request.args.get("group") or "").strip() or None
    stale = []
    entries = (service.bundle(subject, source=src, group_key=group, stale=stale)
               if subject else [])
    if not entries:
        return _no_store(Response("Nothing to download yet — open the subject "
                                  "once so its files are cached.", status=404,
                                  mimetype="text/plain"))
    label = "-".join(x for x in ((subject.get("code") or subject.get("name") or ""),
                                 (group or "")) if x)
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-")[:60] or "helper"
    job = service.ZipJob(src, stale=bool(stale))
    # A HEAD has no body, so it must not start the archive: starting the pump
    # would pull up to eight files nobody asked for.
    body = b"" if request.method == "HEAD" else service.zip_iter(entries, job)
    resp = Response(body, mimetype="application/zip")
    resp.headers["Content-Disposition"] = f'attachment; filename="{label}.zip"'
    resp.headers["Cache-Control"] = "no-store"
    # The WSGI server closes the response when the client disconnects — even
    # before the first byte — and that close is the only reliable cancel signal
    # for a generator that never started.
    resp.call_on_close(job.cancel)
    return resp


bp.add_url_rule("/api/helper/search", methods=["GET"], view_func=api_helper_search)
bp.add_url_rule("/api/helper/status", methods=["GET"], view_func=api_helper_status)
bp.add_url_rule("/api/helper/subject", methods=["GET"], view_func=api_helper_subject)
bp.add_url_rule("/helper/go", methods=["GET"], view_func=open_helper_file)
bp.add_url_rule("/helper/save", methods=["GET"], view_func=save_helper_file)
bp.add_url_rule("/helper/zip", methods=["GET"], view_func=download_helper_zip)
