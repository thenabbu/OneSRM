# Contributing to OpenSRM

Thanks for wanting to help! This guide gets you from clone to merged PR.

## Setup

### Option A: Docker (easiest)

```bash
git clone https://github.com/thenabbu/OpenSRM.git
cd OpenSRM
docker compose up -d
# Access at http://localhost:8083
```

### Option B: Local dev (venv)

```bash
git clone https://github.com/thenabbu/OpenSRM.git
cd OpenSRM
uv venv .venv && source .venv/bin/activate
uv sync --frozen --extra browser
playwright install chromium
DATA_DIR=./data gunicorn -w 1 --threads 8 -t 120 --worker-class gthread -b 0.0.0.0:8084 app.app:app
# Access at http://localhost:8084
```

Python 3.11+, [uv](https://docs.astral.sh/uv/), Node 22 with pnpm 9, and
[just](https://just.systems) are the toolchain requirements. CSS is compiled
ahead of time by `scripts/build-web.sh` (Vite) and committed as
`app/static/dist/assets/app-*.css`.

## Submitting changes

1. **Branch** — create a feature branch from `dev`. `dev` is the integration
   branch; `main` only receives promotions.
2. **Setup** — `just setup` installs the locked Python and Node dependencies.
   It fails when `uv.lock` or `web/pnpm-lock.yaml` is stale.
3. **Check** — `just check` runs Ruff over the whole repository, the static
   gates, every non-browser pytest suite, and the web typecheck/unit tests.
   `just e2e` runs the browser suites; each fixture owns its server.
4. **Test** — everything green before you push. The conventions live in
   [tests/README.md](tests/README.md).
5. **Version** — you normally do not touch it. If a merge to `main` carries
   `app/` or `Dockerfile` changes without moving `VERSION`, the `Release`
   workflow's `bump` job opens a `chore(release)` PR that moves the trio
   (`VERSION` + `pyproject.toml` + `uv.lock`) and auto-merges it once the
   required checks pass: `patch` by default, `minor` when the push carried a
   `feat`, and `major` never automatically — say so in the PR body if a change
   is breaking. The trio is also checked by `check_docs.py` D5 and
   `test_audit_findings` M23, and the number renders on the login page and
   dashboard navbar. The same workflow tags `vX.Y.Z`, publishes the GitHub
   Release whose notes are generated from the commits in the range, and
   refreshes `CHANGELOG.md`. Release notes are not written by hand and do not
   live in the app.
   `main` is protected by required checks, so **nothing pushes to it directly** —
   not a human, not the bot. Everything lands through a PR.
6. **Commit** — one logical change per commit, message = finding + evidence
   + fix + how it was verified.
7. **Push + PR** — open a PR against `dev`. PR CI runs **Lint**
   (`uvx ruff check app/` + `uv lock --check`) and **Tests**
   (`unit` + `docker` + `e2e`). The Docker image is pushed to
   `ghcr.io/thenabbu/opensrm` as `:latest` + `:<VERSION>` — a release push
   only, and only if the tests are green there — plus `:<sha>` on every push.
   Each build publishes **`linux/amd64` and `linux/arm64`** as one manifest
   list, built on a native runner per architecture, so the arm64 VPS can pull
   the same tag the lab does. Deploy is one path: the oclab VPS deploys itself
   after a green build (see [docs/runbook.md](docs/runbook.md)). The lab deploy
   is retired from CI. Merges
   use merge commits with a `merge: <summary>` subject — never squash — so the
   atomic commits stay intact.

### Commit format

```
type: short description

feat: add internal marks tab
fix: captcha timing race condition
docs: update README with new features
ci: add PR trigger to lint workflow
```

### Screenshots in PR and issue bodies

A screenshot proves a UI change, so it belongs in the conversation — never in
the clone. Deleting a committed image later does not shrink the repo, because
the blob stays in history: 179 such files used to cost every clone 10.7 MB.
The shots that predate this policy now sit on that same release, named
`<dir>--<file>` (for example `perf-baseline--baseline-1024x768-login.png`).

```bash
scripts/pr_image.sh login-shot.png
```

That uploads to the rolling `assets` release and prints a markdown line to
paste into the body:
`![login-shot](https://github.com/thenabbu/OpenSRM/releases/download/assets/login-shot.png)`.
In the browser, dragging an image into the body box does the same thing with
GitHub's own attachment store. Same URL, no repo bytes, works in issues too.

Generated shots take a temp dir, not `docs/`:
`scripts/perf_baseline.py --shots-dir /tmp/shots`. `check_docs.py` D14 fails a
new image under `docs/` that no repo text names.

## Design system

The app uses a custom dark daisyUI theme (`openSRM`). Read
[DESIGN.md](DESIGN.md) before touching any template or CSS — the theme has
unusual rules (e.g. `primary` is black, surfaces are inverted). The four
that catch people out first:

- **Tokens only** — never hex colors or Tailwind palette classes
- **Status colors follow thresholds** — ≥75% success, 65–74.9% warning,
  <65% error
- **`primary` is black** — use `accent` (white) for emphasis buttons
- **Borders, not shadows** — no gradients, glows or glassmorphism

## Architecture

- **Flask + Jinja2** — boots through `create_app()` in `app/app.py`;
  templates in `app/templates/`, static in `app/static/`. Routes live in
  nine `app/blueprints/` tables (auth, dashboard, marks, timetable, push,
  feedback, internal, panels, shell), shared decorators in `app/security.py`.
- **Pure code lives outside the monolith** — portal parsers in
  `app/portal/parsers/`, dashboard view models in `app/views/`, the SCOPE
  source in `app/scope/` (client / ops catalogue / sync);
  `app.app` re-exports every moved name so imports and the Dockerfile CMD
  (`app.app:app`) keep working.
- **Two data sources** — the portal scraper (`http_scraper.py` +
  `portal/parsers/`) and the SCOPE SOAP client (`app/scope/`) are independent:
  separate sessions, separate rate limits, separate freshness windows. SCOPE
  writes one `users.scope_json` blob and a feature surface renders only when
  its `SCOPE_FEATURES` slug is on **and** that blob holds a non-empty answer.
- **SQLite** — no ORM, raw SQL through the `app/db.py` repository layer.
  All connections funnel through `app.db.connect()` (10 s busy timeout);
  request handlers share one request-scoped connection closed by the
  teardown, multi-statement units use `with transaction():`.
- **Migrations** — versioned registry in `app/migrations.py`. Add new ones
  with `@migration(version=N, description="...")`.
- **Logging** — `app/logging_setup.py`; use
  `log_with_kv(logger, level, msg, key=value)` for machine-parseable output.
- **Playwright (archived)** — the browser fallback is off by default
  (`PLAYWRIGHT_FALLBACK` unset). When enabled it uses one persistent
  browser instance with a shared context reused per netid (closed when a
  different netid logs in).
- **The client is Preact + TypeScript** — `web/` builds one bundle into
  `app/static/dist/`. Preact renders the ten islands inside server-rendered
  pages; there is no client-side router and every page still works with
  JavaScript off. Zod validates every panel payload at the boundary, Dexie
  owns IndexedDB (`web/src/db/db.ts` is the only module allowed to touch it).
  Build with `pnpm install --frozen-lockfile && pnpm build` in `web/`; the
  commit output (`app/static/dist/` and `app/static/sw.js`) or CI fails on
  staleness. Full detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
- **Service worker** — `app/static/sw.js` is GENERATED by
  `web/workbox-config.js`, which stamps `CACHE_NAME` from a hash of the
  precache manifest and the bytes on disk. Do not hand-edit it and do not bump
  the name by hand: rebuild from `web/` and the name changes if the bundle did.

## CI/CD

- **Lint** — ruff (`app/` only) + `uv lock --check` on every push and PR.
- **Tests** (`.github/workflows/tests.yml`) — five jobs:
  - `unit` — `just check-unit`: Ruff, static gates, and pytest discovery of
    every `tests/unit` test. A new test runs with no workflow edit.
  - `docker` — builds the image without pushing, boots it on an empty
    volume, then seeds a fabricated user and asserts an *authenticated*
    `GET /` renders it (`/login` alone only proves the shell boots).
  - `e2e` — `just e2e`: pytest discovery of every `tests/e2e` browser test.
    Fixtures pick free ports, start and stop their own gunicorn, and clean up
    on failure. The offline-paint suite runs on chromium, webkit and firefox.
  - `vision` — golden drift plus the model-judged screenshot gate.
  - `web` — TypeScript typechecks, vitest, and the committed-dist check.
  - `test_login_guide_server` is deliberately **not** in CI — it performs
    7 real portal logins per run and the portal caps 10/hour per IP. It is
    marked `live_portal` and excluded by default.
    `test_login_guide_check` **is** in CI: it mocks `/api/login` in the
    browser, so nothing reaches the portal.
- **Build** — on push to `main`: the image is built every time but pushed to
  `ghcr.io/thenabbu/opensrm` as `:latest` + `:<VERSION>` only when that push
  moved `VERSION` (a manually dispatched run builds without publishing unless
  `republish` is set), gated on the `tests` job through `build`'s `needs: [meta, meta-dev]`, so a red suite never publishes
  `:latest`. The shipped image omits the browser fallback; build with
  `--build-arg WITH_PLAYWRIGHT=1` to include it. Rollback pins
  `OPENSRM_TAG` (see AGENTS.md "Prod deploy").

- **Scans** — gitleaks / pip-audit / trivy in
  `.github/workflows/scans.yml`, **blocking**. A leaked secret, a vulnerable
  dependency or a fixable HIGH/CRITICAL CVE fails the run.
  [docs/SCANS.md](docs/SCANS.md) covers what each gates and why there is no
  `.trivyignore`-style escape hatch.
- **Deploy (oclab VPS, the only path)** — **automatic**:
  `cd-oclab.yml` deploys `srm.200871.xyz` (production) after a green **Build & Push** on
  `main`. It never builds, it pulls the published `:<VERSION>` image, and it
  runs `scripts/deploy_gated.sh`, so a bad deploy still rolls itself back. The
  key it uses exists only on the VPS and can run three verbs (`status`,
  `verify`, `deploy <version>`). After a deploy the job checks the running tag
  and the image's revision label against the commit it built. After a skip, when
  the box already ran that tag, it checks the tag only: that image came from an
  earlier commit, so the revision cannot match this one.
- **Deploy (lab prod)** — **retired**: on 2026-11-18 the database, the two keys
  and the hostname `srm.200871.xyz` moved to the oclab box. The lab container is
  stopped with `restart=no`, and its volume is kept for rollback only. There is no
  lab workflow, no `production` environment and no watcher. Do not add one back.
  To roll back, point the `srm` record at the lab tunnel, start the container, and
  copy back any rows oclab accepted. See [docs/runbook.md](docs/runbook.md).

### Branches and environments

`dev` is the integration branch; `main` is production. Feature work branches off
`origin/dev` and PRs into `dev`. `main` receives only a promotion from `dev`, a
`hotfix/<slug>`, or release tooling, and `promotion-guard` enforces that by check
name. Promotion is a merge commit, then `dev` fast-forwards onto `main`
(`git checkout -B dev origin/main && git push origin dev`); never delete `dev`,
because doing so re-targets every open PR at `main`.

A green `dev` push publishes `:dev-<shortsha>` and `:dev`, then
`cd-oclab-dev.yml` deploys `srm-dev.200871.xyz` through the box's
`deploy-dev <sha>` verb. That verb recreates only `opensrm-dev` with
`--no-deps`; prod and staging share one compose file and one `.env`, so a bare
`docker compose up -d` would recreate production. `exp/<slug>` branches are
created only by a human, and `exp-guard` fails a promotion carrying one.

## Portal rate limits

OpenSRM protects the SRM portal on purpose. When testing, be aware:

- **Per NetID:** 3 scrapes per 10 minutes — counted only when the sync
  actually runs; a queue-timeout / busy / cooldown / budget rejection is
  free.
- **Refresh cache window:** a refresh within `SYNC_MIN_INTERVAL_S`
  (default 300 s, `0` disables) of the last completed sync is answered from
  stored data — no portal request, no quota charge.
- **Sync queue:** a second sync waits up to `SYNC_QUEUE_WAIT_S` (default
  45 s, `0` = refuse immediately) for a running one — logins ahead of
  refreshes — before it gets the busy 503. `SYNC_MAX_CONCURRENCY`
  (default 1) is how many pipelines may run at once.
- **Per IP:** 10 login attempts per hour.
- **Aggregate server→portal budget:** 30 requests per 10 minutes (full
  logins + preflights share 20, preflight capped at its own 10, refresh
  floor 10).

Don't hammer the portal during testing.

## Test hygiene

- Tests are pytest tests. Every test gets an isolated temporary `DATA_DIR` and
  a migrated SQLite database from `tests/conftest.py`.
- Browser suites use the fixtures in `tests/e2e/conftest.py`; they must not
  read a developer's `.env`, fixed port or existing database.
- Tests mint session cookies and never hardcode credentials — keep it that
  way, and never loop the live-portal suites.
- Every fabricated id in a committed test uses the `zz9999` / `xx0001`
  placeholders: the repo is public.

## Questions?

Open a discussion on GitHub or reach out on Discord.
