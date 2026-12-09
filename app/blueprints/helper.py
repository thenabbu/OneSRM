"""Helper tab JSON: suggestion search, readiness polling, nothing else.

Separate from the page route on purpose — the page is server-rendered from the
same service layer, and these two endpoints only let the browser (a) type-ahead
against the cached catalog and (b) reload once a background fill has landed.
Contract: 401 JSON for anonymous, never a redirect; Cache-Control: no-store.
"""
import re

from flask import Response, jsonify, redirect, request

from ..app import get_current_user
from ..helper import service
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


def download_helper_zip():
    """GET /helper/zip?subject=&name=&sem= -> every resolved file, as one zip.

    Streamed: the archive starts arriving before the last file is fetched. The
    first visit to a subject can take ~10 s (each item costs one extra request
    to turn a viewer page into a direct link) and the browser shows progress.
    """
    if not get_current_user():
        return redirect("/login")
    subject = _resolve(request.args)
    src = (request.args.get("src") or "").strip().lower()
    src = src if src in service.SOURCES else None
    entries = service.bundle(subject, source=src) if subject else []
    if not subject or not entries:
        return _no_store(Response("Nothing to download yet — open the subject "
                                  "once so its files are cached.", status=404,
                                  mimetype="text/plain"))
    label = (subject.get("code") or subject.get("name") or "helper")
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-")[:60] or "helper"
    resp = Response(service.zip_iter(entries), mimetype="application/zip")
    resp.headers["Content-Disposition"] = f'attachment; filename="{label}.zip"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


bp.add_url_rule("/api/helper/search", methods=["GET"], view_func=api_helper_search)
bp.add_url_rule("/api/helper/status", methods=["GET"], view_func=api_helper_status)
bp.add_url_rule("/api/helper/subject", methods=["GET"], view_func=api_helper_subject)
bp.add_url_rule("/helper/zip", methods=["GET"], view_func=download_helper_zip)
