# AGENTS.md — repo facts (OneSRM)

Flask monolith that scrapes the SRM student portal over pure HTTP and renders
attendance / marks / timetable dashboards. Jinja templates + a **pre-compiled**
Tailwind 4 + daisyUI 5 stylesheet (no runtime CDN). Design rules live in
`DESIGN.md`; the workflow skill lives outside this repo.

## Required checks

Develop and commit in a worktree, push the branch, then open or update its PR.
GitHub Actions runs the required checks for that PR head. Use the gate command
from the worktree to read those results.

```bash
bash scripts/gates.sh             # current required PR checks
bash scripts/gates.sh --watch     # wait for the required checks
bash scripts/gates.sh 123         # PR number from a detached worktree
```

Exit 0 means GitHub reports the required checks green for local `HEAD`, exit 1
means a required check failed, and exit 3 means checks are pending or missing.
Exit 2 means the gate could not check this checkout or PR. If HEAD moves, check
the new commit. The workflow files own the suite lists and GitHub branch
protection owns the required check names.

GitHub Actions runs the full gate, Docker builds, Playwright, golden capture,
and web builds. Keep the Hermes host for edits and focused, lightweight checks.
Oracle can run selected offline unit tests through `onesrm-compute oracle`.
Use the GitHub PR as the full verification entry point.

## Where things run

- **Local dev**: repo at `/opt/data/opensrm-repo` on the hermes host, venv
  `.venv` (managed by `uv`). pnpm only in `web/` — never npm — and the CSS is
  compiled ahead of time by Vite (`bash scripts/build-web.sh`) into the committed
  `app/static/dist/assets/app-*.css`.
- **Prod**: oclab VPS (`ssh oracle`), container `onesrm`, compose project
  `/docker/onesrm`, at `https://srm.200871.xyz` behind Cloudflare + Caddy.
  Operator detail: `docs/runbook.md`. It deploys itself after a green build of
  `main`; nothing deploys it by hand.
- **Staging**: the same box, service `onesrm-dev` in the same compose project,
  at `https://srm-dev.200871.xyz`. It deploys itself after a green build of
  `dev`. Prod and dev share one compose file and one `.env`, so any command that
  touches dev must use `--no-deps` and name the one service.
- **Do NOT touch** `flights.200871.xyz` (DNS/ingress) — another agent owns it.

## Layout

```
app/app.py            # create_app() factory (data dir, secret, migrations, OCR prewarm)
                      # + views, session/auth, portal budget, sync orchestration;
                      # re-exports every name that moved out
app/config.py         # AppConfig (frozen dataclass) + from_env(): boot env read ONCE
app/db.py             # sqlite layer: connect(), request-scoped db(), transaction(),
                      # repository — ALL SQL lives here
app/blueprints/       # FlatBlueprint route tables (GO: all routes live here, not in app.py):
                      # auth · dashboard · marks · timetable · push · feedback · internal
                      # Route inventory: scripts/url_map_dump.py | wc -l
app/security.py       # shared route decorators (require_login)
app/state.py          # RateLimiter · ProgressTracker · PortalHealth — every in-memory
                      # limit behind ONE lock with TTL pruning
app/portal/parsers/   # pure portal-HTML parsers: attendance, marks, timetable, exams,
                      # personal, feedback
app/scope/            # SECOND data source — SRM's SCOPE mobile backend over REST:
                      #   client.py (thin adapter over the vendored scope_sdk:
                      #              session shape, method registry, typed faults)
                      #   ops.py    (46-operation catalogue + FEATURES: slug → ops)
                      #   sync.py   (session, hot/cold TTLs, connection pool,
                      #              preserve-if-empty; writes users.scope_json)
scope_sdk/            # vendored scope-sdk 0.2.5 (stdlib-only, copied verbatim —
                      # never fork it): aps1 endpoint, double-AES crypto, method
                      # registry, typed models
app/views/            # dashboard view models: attendance budgets, marks derivation,
                      # ticker, academics/fees/campus, LAYOUT+WIDGETS registries
app/http_scraper.py   # pure-HTTP portal pipeline (archived Playwright fallback)
app/migrations.py     # versioned schema; runs inside create_app()
                      # Count them: grep -c '@migration(version=' app/migrations.py
app/templates|static/ # daisyUI v5, pre-compiled dist CSS (app/static/dist/), theme tokens in partials/theme.html
tests/unit/           # no-server suites
tests/e2e/            # Playwright DUTs
egress/               # CF Worker egress proxy + PoCs — NOT in the image (.dockerignore)
ops/observability/    # OPTIONAL metrics stack beside the app (never in the image)
docs/                 # runbook.md · audit/ · push.md · SCANS.md · perf/ · screenshots/
scripts/              # gates.sh · check_docs.py · check_architecture.py ·
                      # pr_preflight.sh · post_deploy.sh · url_map_dump.py · perf_baseline.py
.github/workflows/    # tests.yml (unit+docker+e2e, PR gate) · build.yml · lint.yml ·
                      # scans.yml (blocking); SHA-pinned actions; `uv lock --check`
```

See `.github/workflows/tests.yml` for the exact suite list.

## Dev loop

1. Edit in a worktree based on `origin/dev`. Run focused checks as needed.
2. Commit, push the feature branch, and create or update a PR targeting `dev`.
3. Use `bash scripts/gates.sh --watch` and record the passing PR head and run links.

If `web` reports generated asset drift, run `bash scripts/gates.sh --artifact web`.
After `web` is green, `bash scripts/gates.sh --artifact golden` can recover a
golden-data patch from a failed `e2e` run. These commands print the downloaded
patch path for the current PR head. Read the failed check and review the patch
with `git apply --stat` and `git apply --check` before applying it. Commit the
reviewed generated changes and push again. Commit a web patch before taking a
new golden patch so the capture uses the updated bundle.

Fresh DB per boot: `DATA_DIR=$(mktemp -d)`. Pick a free port first —
8084/8085 get squatted. Migrations run inside `create_app()`.

## CI / merge / release

- **Branches: `dev` is the integration branch, `main` is production.**
  Work branches off `origin/dev` (that is what `scripts/wt.sh new <slug>` cuts),
  and every feature PR targets `dev`. `main` receives only a promotion from
  `dev`, a `hotfix/<slug>`, or release tooling; `promotion-guard.yml` fails any
  other head branch.
- **Promotion** = merge `dev` into `main` as a merge commit, then fast-forward
  `dev` onto `main` (`git checkout -B dev origin/main && git push origin dev`).
  Never delete `dev`: deleting it silently re-targets every open PR at `main`.
- `exp/<slug>` branches are created only by a human. `exp-guard.yml` fails a
  promotion that carries one. It detects, it does not prevent.
- Merge commits, never squash. Atomic commits: finding + evidence + fix + how verified.
- **Commit email**: `scripts/wt.sh new <slug>` sets it per-worktree and installs a
  pre-commit hook that refuses a commit in the canonical checkout. If you commit
  by hand, pass `-c user.email=128571614+thenabbu@users.noreply.github.com`; the
  wrong one does not link the commit to the account.
- CI jobs: **Lint** (`ruff` + `actionlint` + `uv lock --check`) · **Tests**
  (`unit` + `docker` + `e2e` + `web`; the `web` job runs the pnpm typecheck and
  vitest, and the committed-dist check) · **Build & Push** (GHCR `:latest` + `:<VERSION>`, and
  nothing else — published only on the push that moves `VERSION`,
  `build` needs `[meta, meta-dev]` on `main`) · **Scans** (blocking). No `:<sha>` tag:
  GHCR names each package version after a tag it carries, so a sha tag made the
  package list read like random words (`a9c2598`) instead of `2.12.0`.
  A red `unit`/`e2e` on a PR is a real failure, not a flake.
- Release = `VERSION` + `pyproject.toml` + `uv.lock` **in one commit**. You do not have
  to remember it: if a push to `main` carries `app/` or `Dockerfile` changes and `VERSION`
  did not move, `release.yml`'s `bump` job opens a `chore(release)` PR with the trio
  (`patch`, or `minor` when the push carried a `feat`; major is always a human decision)
  and auto-merges it once the 7 required checks pass. Tagging and the Release itself are
  the same workflow's `release` job: it tags `vX.Y.Z` and publishes a GitHub Release whose
  body is generated from the commits (`scripts/release_notes.py`), then refreshes
  `CHANGELOG.md` through a second auto-merged PR. The app carries **no** release-notes
  feed — GitHub Releases is the changelog, and `test_audit_findings` M27 fails if an
  in-app feed ever comes back.
- **`main` takes no direct pushes** (7 required checks, plus the two guards).
  Both bot jobs therefore go through a PR; a `git push origin HEAD:main` inside a
  workflow returns GH006 and leaves its work unlanded. M28 fails if one comes back.
- **Require the BARE check names** (`unit`, `docker`, `e2e`), never the
  `tests / unit` form. A `pull_request` run reports bare names; only the
  reusable call from `build.yml` reports the prefixed ones. Requiring the
  prefixed form leaves checks that never report, and the PR blocks forever while
  every visible job is green.
- Backfilling old tags/Releases is `scripts/backfill_releases.sh` (it skips tags that
  already exist); versions that exist as tags but not as Releases need the same treatment
  or `CHANGELOG.md` silently misses them.
- Deploy is one path, to the oclab VPS, and it runs itself after a green build
  (`cd-production.yml` → the box's forced-command verb `deploy`; the GitHub
  environment `production` restricts it to `main`). Staging is the same
  shape through `cd-development.yml` and the `deploy-dev <sha>` verb. Both verbs
  live on the box, not in this repo, and both workflows share the `deploy`
  concurrency group so prod and staging never overlap on that host.
  `scripts/pr_preflight.sh` is the pre-merge
  verifier.

## Safety rules (non-negotiable)

- **No secrets in the tree, ever.** All secrets come from env. The egress gate reads
  `SRM_PROXY_TOKEN`.
- **No portal credentials hardcoded.** Tests mint session cookies; they never log in.
  `test_login_guide_server.py` performs real logins — local only, never in a loop (the
  portal caps attempts per IP).
- **Trust CF headers only when `cf-ray` is present.** HSTS is cf-ray-gated on purpose so
  plain-HTTP dev still works.
- **Never write PII into the repo** — it is public. Seeds use fabricated identifiers, and
  `docs/screenshots/` is in scope (the netid renders in the navbar).
- **Rate limits** all live in `app/state.py`, one lock per structure, TTL pruning on
  access. Sync quotas, login attempts, the aggregate portal budget, the queue wait and the
  portal cooldown are all there; read the constants in code, not from this file.
- Before touching a live DB: snapshot first (`sqlite3 ".backup"`, WAL-safe).

## Code gotchas

- **Routes live in `app/blueprints/`, not `app/app.py`.** `grep '@app.route' app/app.py`
  returns nothing — the blueprints register via `bp.add_url_rule`.
- `ss` does not exist on this host — check a port with a python socket bind.
- Flask test client: pass cookies via `set_cookie`; a `Cookie` header in `headers=` is dropped.
- Timetable `DAY_ORDER` uses full weekday names (`Monday`, not `Mon`).
- **SW cache name**: read it out of `app/static/sw.js` and bump it whenever
  `app/static/` changes; `test_sw.py` derives it. Never quote the value in a doc.
- Editing `pyproject.toml` without `uv lock` fails CI.
- The login-page version badge reads the `VERSION` file, not `pyproject.toml`.
- **SQLite**: every connection funnels through `app.db.connect()` (busy timeout, journal
  mode). Never call `sqlite3.connect` directly. Handlers share one request-scoped
  connection closed by `teardown_appcontext`; scripts and threads own and close their own.
  Forensics on a WAL database must copy `-wal` and `-shm` too, or use `.backup`.
- The portal login page markup itself contains `captcha` and `invalid` — classify a
  rejection on the alert-heading text, never on those tokens.
- **`hidden` attribute OR the class, never both** on one node (one visibility mechanism).
- Editing CSS/JS by script: `grep -c "/\*"` must equal `grep -c "\*/"` afterwards.

## Architecture diagram

`docs/architecture.png` is pre-rendered (GitHub's mermaid engine cramps blocks). Regenerate
with `python3 scripts/build_arch_diagram.py`, which asserts the grid/label rules and fails
on an off-edge port, a crossing segment, or a label collision. Read `docs/diagrams.md`
before touching it. Ship html + png + generator together.

## Finishing a card

When the work is done, complete the kanban card **with a result**. A card closed with an empty result
is indistinguishable from a card whose worker gave up: it cannot be audited later, it gets respawned
because nobody can see the work already landed, and the orchestrator has to rebuild the evidence from
`git log` and `gh` after the fact.

```
hermes kanban complete <id> --result "DELIVERED: PR #N merged as <sha>. Tests <run-url> SUCCESS.
What changed, in two lines. What you could NOT verify, said plainly."
```

Evidence means a pushed SHA plus a CI run URL — not "tests pass". If a completion contract is a PR URL
the gate checks every required check on the **PR head**, so the PR has to be green before you complete,
not after.

**Checkpoint, don't hoard.** A run can die at its time cap with the work finished but unpushed - and a dead
worker takes its worktree with it. `git add -A && git commit && git push -u origin <branch>` within about 20
minutes of starting, then again whenever a test passes; do not wait for the whole suite to be green. A pushed
red branch is recoverable and a retry resumes from it; an unpushed green worktree is gone. Skip
`git add -A` if `.hookdir` or `web/node_modules` are untracked (`.hookdir` is gitignored now, node_modules is
not) - prefer naming the files you changed.
