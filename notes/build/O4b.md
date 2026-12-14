# O4b · login/portal terminal outcomes (subcard of landing unit PR4)

Base: `origin/dev` `9dfa73e68e0d6f6cc23e1b1a896346b66fc99a67` (O3 exporter rewrite merged).
Branch `feat/obs-login-portal`, worktree `/opt/data/cache/scratch/obs-login-portal/wt`,
own `.venv` from `uv sync --frozen`. `git status` at start: clean, up to date with origin/dev.

## Baseline (measured before any change; fabricated netid `zz0base`, fetch/persist stubbed)

Four accepted `/api/login` attempts (ok, `bad_credentials`, `portal_blocked`, and a portal
fetch that succeeds then fails to persist) plus two `/api/refresh` attempts:

| attempt | HTTP | series written |
|---|---|---|
| ok | 200 | `onesrm_login_duration_seconds` +1 |
| bad_credentials | 401 | nothing |
| portal_blocked (simulated upstream reject) | 503 | nothing |
| post-fetch commit failure | 500 | `onesrm_login_duration_seconds` +1 (!) |
| fresh refresh | 200 | `onesrm_refresh_duration_seconds{kind="synced"}` |
| cached refresh | 200 | same series |

`onesrm_login_duration_seconds_count 2` for four attempts, one of them a 500. No outcome
dimension anywhere: a true credential rejection, a WAF/blocked page and a local busy refusal
were indistinguishable in metrics, and a login whose persistence failed counted as a success.
`onesrm_operation_total`, `onesrm_operation_duration_seconds` and `onesrm_parse_total` were absent.

## Plan

1. One terminal observation per accepted attempt: `onesrm_operation_total{operation,outcome}` +
   `onesrm_operation_duration_seconds{operation,outcome}`, login vocabulary
   `ok|bad_credentials|upstream_reject|local_refusal|unexpected|unclassified`.
2. `ok` only after `persist_sync`/`ensure_user_row` AND the session cookie are issued.
3. `onesrm_parse_total{source="portal",feature="fees",outcome}`: recognized zero-dues is
   `valid_empty`, a header-less page is `failed`, an unknown shape is `unclassified`.
4. Refresh: `fresh|cached|partial|refused|failed` per attempt, plus cache age and lock wait in
   their own histograms (never folded into work time).


## After (same fixture, one commit later)

| attempt | HTTP | series |
|---|---|---|
| ok | 200 | `onesrm_operation_total{operation="login",outcome="ok"} 1` + one duration observation |
| `bad_credentials` | 401 | `{operation="login",outcome="bad_credentials"} 1` |
| `portal_blocked` (simulated upstream reject) | 503 | `{operation="login",outcome="upstream_reject"} 1` |
| post-fetch commit failure | 500 | `{operation="login",outcome="unexpected"} 1` and **zero** added `ok` |
| refresh, stored marks + empty marks answer | 200 | `{operation="refresh",outcome="partial"} 1` |

Four attempts, four terminal observations, one each. `onesrm_login_duration_seconds` and
`onesrm_refresh_duration_seconds{kind}` are gone: one outcome-labelled histogram now answers
"how long did the student wait and how did it end" for both operations.

## What changed

1. `app/routes_sync.py`
   - `_op_done(operation, outcome, t0)` — the ONE emit point, called at every terminal
     branch of `/api/login` and `/api/refresh`. `_LOGIN_OUTCOME` is the bounded kind→outcome
     table (local refusals never left the code; upstream rejects answered but did not accept;
     `bad_credentials` is the portal's own verdict; `unclassified` is the fallback).
   - `api_login`: `login_t0` starts before IP admission, so a refusal is observed too. The
     success tail (`persist_sync`/`ensure_user_row` → SCOPE kick → session token → cookie) is
     inside one try: any failure there records ONE `unexpected` and re-raises, so the 500
     that follows adds no `ok`. The "login ok" log line and the `login_ok` usage event moved
     AFTER the commit for the same reason.
   - `_scope_only_credential_check` returns `(payload, status, outcome)`: "no stored row to
     compare against" is a local refusal, not a credential verdict.
   - `_refresh_core`: `fresh|cached|partial|refused|failed` from the columns
     `_merge_fetch_result` kept (`preserved`), joiners inherit the runner's outcome through
     `flight["outcome"]`, `refresh_auto` keeps background stale-syncs out of the
     student-facing distribution, persist/SCOPE-kick failure is `failed` and re-raises.
     `onesrm_refresh_cache_age_seconds` and `onesrm_refresh_lock_wait_seconds` record the
     two numbers the code already measured but only logged.
   - `_merge_fetch_result` now also returns `preserved`; `persist_sync` returns it.
2. `app/http_scraper.py` — `_record_parse(feature, value, empty_value)` emits
   `onesrm_parse_total{source="portal",feature,outcome}`; wired at the fees page.
   `[]` (recognised "No fee Due Raised") is `valid_empty`, `None` (header contract gone) is
   `failed`, an unknown shape is `unclassified`. Labels only — no page text, no length.
3. `app/metrics.py` — definitions + bucket sets for the five new families, and the two
   superseded duration definitions removed.
4. `docs/runbook.md` — the wait-time row names the new families.
5. `scripts/build_dashboard.py` + the committed dashboard JSON — three panels repointed.
   This is O5's file, but `test_observability_assets` fails any dashboard series that is
   absent from `app/`, so leaving them would have been a red gate, not a handoff.
6. `tests/unit/test_login_outcomes.py` (new, 13 checks) + fees parse outcomes pinned in
   `test_metrics.py::t_parse_empty` + a CI step.

## Composition with PR #410 (O4a) — resolved at merge

#410 merged to `dev` first, so both terminal refresh counters existed at once:
`onesrm_refresh_total{feature_group="portal",outcome}` from O4a and this branch's
`onesrm_operation_total{operation="refresh",outcome}`. The plan names the
`onesrm_operation_*` family, so that is the one kept and O4a's copy is gone:

- `app/feature_freshness.py`: `refresh()`, `REFRESH_OUTCOMES` and `FEATURE_GROUPS` deleted;
  the module docstring now points the journey outcome at `routes_sync._op_done`.
- `app/routes_sync.py`: `_outcome()` and `_record_refused()` deleted (both only fed the
  removed family); `api_refresh`'s two refusal branches call `_op_done` directly.
- `app/metrics.py`: `onesrm_refresh_total` definition deleted.
- `tests/unit/test_feature_freshness.py`: its two refresh-outcome tests now assert
  `onesrm_operation_total`, so the refresh suite keeps that coverage instead of losing it.

O4a's other families are untouched — `onesrm_feature_responses_total`,
`onesrm_fallback_served_total`, `onesrm_scope_result_total`, the per-column
`feature_clocks_json` advance and the `preserved` return all still drive the served-freshness
work. Only the duplicate terminal counter left.

O4a's `_wait(kind)` calls also went: they wrote the superseded
`onesrm_refresh_duration_seconds{kind}`, which folded a cache hit and a join wait into the
same histogram as real work time. Cache age, lock wait and work duration each have their own
family here, which is the split the card asks for.

`git merge origin/dev` produced seven conflict hunks, all in `app/routes_sync.py`: they were
`_advanced`/`_advance_clocks` (kept verbatim from dev), one comment, and the five refresh
branches, where this branch's single `_done(outcome)` replaced dev's `_wait()`+`_outcome()`
pair. No force-push, so the merge commit is ordinary history on the topic branch.

## Verification (code head 70847d51; branch head aa9cfb2e)

- `tests/unit/test_login_outcomes.py` 12/12 (post-fetch commit failure → 500, zero ok, one
  observation; session failure → same; credential vs upstream reject distinguishable; local
  refusal + `unclassified`; fees `valid_empty`/`parsed`/`failed`/`unclassified`; refresh
  fresh/partial/failed/refused/cached one each; no credential or page text in logs or exposition).
- All 78 CI unit suites run the way `.github/workflows/tests.yml` runs them: 78/78 exit 0
  (three suites need CI's `PYTHONPATH=.`; identical at base).
- `gates.sh --fast` → GATES GREEN (lint, actionlint, uv lock, architecture, docs, icons,
  css, promtool, dashboard-current, web vitest).
- `capture_golden.sh --check --no-screens` → golden OK at head (no drift: a boot scrape
  renders no operation series).
- `promtool check metrics` on a real 21.8 KB scrape containing the new families → exit 0.
- `git diff --quiet origin/dev -- scope_sdk` → clean.
- Final head aa9cfb2e carries only notes + the dashboard repoint over 70847d51 (no `app/`
  file), and `gates.sh --fast`, `test_observability_assets`, `test_login_outcomes`,
  `test_metrics` and `test_exporter_contract` are green at it.

## Verification at the composition head 28e8cf5a

- The duplicate counter is gone: `onesrm_refresh_total` appears nowhere in `app/`, `tests/` or
  `ops/`; `promtool` and `build_dashboard.py --check` are green, so no rule or panel names it.
- `tests/unit/test_login_outcomes.py` 13/13 (new check: a joiner inherits the runner's single
  outcome, records one lock wait, and never fetches the portal).
- Failing-before, same file: 1/13 against base `5572e194` — `one ok expected, got 0`, `the
  attempt must still be observed once`, `AttributeError: module 'app.http_scraper' has no
  attribute '_record_parse'`. The lone pass is the "no credential in logs" negative check.
- `tests/unit/test_feature_freshness.py` 19/19 and `tests/unit/test_metrics.py` 12/12 on the
  merged tree, after repointing #410's two refresh-outcome tests at `onesrm_operation_total`.
- `gates.sh --fast` → GATES GREEN.
- `SKIP_E2E=1 bash scripts/gates.sh` → GATES GREEN (PARTIAL), exit 3, 90 steps PASS and 0 FAIL:
  every lint, every static gate and all 78 unit suites.
- Pending: the browser legs. `capture_golden.sh --check --no-screens` failed with
  `sqlite3.OperationalError: unable to open database file`, which is the shared-lab collision
  below and not a diff. Re-run it on an idle box.

## The shared `/tmp` paths in this repo's tooling

`scripts/capture_golden.py` pins `DATA_DIR = "/tmp/osrm-premig"` and `seed()` opens with
`shutil.rmtree(data_dir)`, so two capture runs at once delete each other's database:
`unable to open database file`, every page 500s, and the capture reports a bare
`TimeoutError: Page.wait_for_function: Timeout 15000ms exceeded`. That looks like a layout
regression and is not one — with a fresh `DATA_DIR` the same tree answers `/healthz` 200 and
`/academics` 302. The same collision destroyed a full-gate log written to `/tmp/gates-full.log`
mid-run, which surfaced as a pass count going *backwards*. Both need a per-run path before they
can be trusted under concurrent agents.

## Not proved

Live portal login (never allowed: fabricated identities, stubbed upstreams), a real browser
session cookie, and a prod scrape through the O3 sampler. The dashboard panels were not
rendered against a live Prometheus.

## Baseline vs after, in one line

Before: four accepted login attempts wrote one outcome-less histogram and the 500-after-fetch
counted as a login; after: four attempts, four labelled observations, `ok` only when a session
was actually issued.
