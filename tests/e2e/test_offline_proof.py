"""Offline read-path proof — pytest port of scripts/offline_proof.sh.

The shell script orchestrated four legs across a live gunicorn, two browser
drivers (tests/e2e/route_paint.py, tests/e2e/offline_paint.py) and a static grep
over the service worker.  The same four legs now run as one module-scoped flow
per engine; every assertion the shell and the drivers made is a recorded
``(source_line, name, ok, detail)`` row, and pytest asserts the rows instead of
the script calling ``sys.exit``.

  1 ONLINE    /api/attendance returns the island payload the cache stores.
  2 ROUTES    all 8 islands PAINT rows after hydration, in a real browser.
  3 OFFLINE   with the server killed, the same page still paints rows from
              Dexie (and the caption is well-formed if stale data shows one);
              on Chromium, logout then leaves no IndexedDB database, no cached
              shells and lands on /login.
  4 PII       the service worker never caches panel HTML — it answers an
              offline HTML request with a generic 503, never a caches.match()
              of a previous response (that response holds the student's PII and
              an offline worker cannot bind it to the current session).

Engines: ``OPENSRM_E2E_ENGINES=chromium,webkit,firefox`` (comma-separated,
default ``chromium``).  Each engine gets its own server on a free port and its
own fresh DATA_DIR — the offline leg kills that server, and a killed server
cannot be reused for the next engine.  A missing browser build is a FAILURE,
never a skip: no browser means the route paint and the offline path are
unproven.

Run:
  PLAYWRIGHT_BROWSERS_PATH=/opt/data/home/.cache/ms-playwright \\
      .venv/bin/python -m pytest tests/e2e/test_offline_proof.py -q
"""
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tests import _scope_fixture, _seed
from tests.e2e import _offline_flow
from tests.e2e.conftest import stop_server

ENGINES = [e.strip() for e in
           os.environ.get("OPENSRM_E2E_ENGINES", "chromium").split(",") if e.strip()]

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SW_PATH = os.path.join(REPO, "app", "static", "sw.js")

# Floor on the recorded rows, so a flow that silently stops early cannot pass as
# "all recorded checks are green".  A full Chromium run records 28 rows (13
# browser + 8 routes + 2 API + 5 proof bookkeeping) and WebKit/Firefox record 24
# (logout is Chromium-only).  When the dead server leaves Chromium on an error
# page the three logout-wipe rows cannot be read and 25 are recorded — 24 is the
# honest floor.
MIN_CHECKS = 24


def _seed_before_boot(data_dir):
    """SEED BEFORE THE SERVER STARTS.

    Seeding a fresh DATA_DIR while gunicorn is already migrating the same file
    made both processes race on migration v1 ("table users already exists"), and
    the server then served a half-built DB.  `seed_rich` gives every panel real
    rows; the SCOPE fixture answers the data-gated ops (/campus, /academics,
    /fees 404 without a blob).
    """
    data_dir = str(data_dir)
    # DATA_DIR is read at app import time (AppConfig.from_env), so the env must
    # be right BEFORE the module loads — otherwise the default points at "/app".
    os.environ["DATA_DIR"] = data_dir
    import app.app as A

    A.DATA_DIR = data_dir
    A.DB_PATH = os.path.join(data_dir, "srm.db")
    A.app.config["DATA_DIR"] = data_dir
    A.app.config["DB_PATH"] = A.DB_PATH
    A.init_db()
    _seed.seed_rich()
    _scope_fixture.inject(data_dir)


@pytest.fixture(scope="module", params=ENGINES, ids=lambda e: f"engine-{e}")
def flow(request, server_factory, tmp_path_factory):
    """Run the whole proof once per engine; return its recorded rows."""
    engine = request.param
    rows = []

    def chk(name, ok, detail=""):
        rows.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    data_dir = tmp_path_factory.mktemp(f"offline-proof-{engine}")
    _seed_before_boot(data_dir)
    from app.scope.ops import FEATURES
    # SCOPE_FEATURES is DERIVED from app.scope.ops.FEATURES — the registry the
    # server gates on — not hand-copied: /campus 404ing because its slug was
    # missing would grade the runner's fault as a broken route.
    srv = server_factory(data_dir=data_dir,
                         env={"SCOPE_FEATURES": ",".join(FEATURES)})
    # start_server already waited for /login to answer 200.
    chk(f"server answering on {srv.port}", True, srv.base)
    token = _seed.mint_token()
    chk("session token minted", bool(token))

    rows.extend(_offline_flow.run_api_probe(srv.base, token))

    route_rows = _offline_flow.run_route_paint(srv.base, token, engine)
    rows.extend(route_rows)
    routes_painted = (len(route_rows) == len(_offline_flow.ROUTES)
                      and all(r[2] for r in route_rows))
    chk(f"routes [{engine}]: all 8 islands painted rows after hydration",
        routes_painted,
        "" if routes_painted else "at least one island did not paint (see the per-route lines above)")

    off_rows = _offline_flow.run_offline_proof(
        srv, token, engine, kill=lambda: stop_server(srv))
    rows.extend(off_rows)
    offline_painted = all(r[2] for r in off_rows)
    chk(f"browser [{engine}]: offline reload painted rows from Dexie + age caption",
        offline_painted,
        "" if offline_painted else "offline reload did not paint (see above)")

    down = _offline_flow.server_is_down(srv.base)
    chk(f"server is down after the {engine} offline leg", down,
        "" if down else f"server [{engine}] still reachable — offline leg cannot be proven")

    passed = sum(1 for r in rows if r[2])
    print(f"\n  offline proof [{engine}]: {passed} checks PASS, "
          f"{len(rows) - passed} FAIL, {len(rows)} recorded")
    return engine, rows


def test_every_recorded_check_passes(flow):
    engine, rows = flow
    failed = [r for r in rows if not r[2]]
    assert not failed, (
        f"[{engine}] {len(failed)}/{len(rows)} checks failed:\n"
        + "\n".join(f"  line {line}: {name} — {detail}"
                    for line, name, _ok, detail in failed))
    assert len(rows) >= MIN_CHECKS, (
        f"[{engine}] only {len(rows)} checks recorded (floor {MIN_CHECKS}) — "
        "the proof did not run to the end")


def _html_branch(sw):
    """The service worker's `text/html` branch, isolated.

    Same slice the shell script's `awk "/text\\/html/,/^  }/"` took: from the
    first line mentioning text/html to the branch's closing brace.  Scoping
    matters — the other branches legitimately use caches.match() and cache.put().
    """
    lines = sw.splitlines()
    start = next((i for i, line in enumerate(lines) if "text/html" in line), None)
    if start is None:
        return None
    for end in range(start + 1, len(lines)):
        if lines[end].startswith("  }"):
            return "\n".join(lines[start:end + 1])
    return "\n".join(lines[start:])


def test_service_worker_never_caches_panel_html():
    """Leg 4: the shell page carries no PII — it is never cached at all.

    Rule (sw.js, audit run-1 #12): on an offline HTML request the worker returns
    a GENERIC 503 page, never a caches.match() of the previous response — cached
    HTML holds attendance/marks PII and an offline worker cannot bind a cached
    entry to the current session, so a shared profile could show the previous
    student's dashboard.
    """
    with open(SW_PATH, encoding="utf-8") as fh:
        sw = fh.read()
    branch = _html_branch(sw)
    assert branch is not None, "sw.js has no HTML branch — the PII proof cannot run"
    # `status: 503` and its minified form `status:503` — the worker is built by
    # terser, which drops the space.
    assert re.search(r"status: ?503", branch), \
        "HTML branch does not return the generic 503 page"
    assert "caches.match(e.request)" not in branch, \
        "HTML branch falls back to caches.match — that would serve cached PII"
    assert "cache.put(e.request, resp" not in branch, \
        "HTML branch writes responses into the cache"
