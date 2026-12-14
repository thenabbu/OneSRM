# O4a · per-feature served freshness (app level)

Base: `origin/dev` 9dfa73e68e0d6f6cc23e1b1a896346b66fc99a67 (O3 merged). Branch `feat/obs-scope-freshness`, PR #410.
Worktree: `/opt/data/cache/scratch/obs-scope-freshness/wt`, own `.venv` from
`uv sync --frozen --extra browser` (the extra is what `test_metrics` and the e2e legs need).

## Why this task exists (measured at head 16a5e77f, before this change)

Fixture = fabricated `pb0001`: portal marks 3 days old, portal attendance 3 days old, then a sync whose
marks answer is empty (so the merge KEEPS the stored marks and only `last_fetch` advances).

```
old-valid-empty label: valid_empty          # an empty answer 3 days old reports as CURRENT
kept marks -> freshness fresh=1 stale=0     # 3-day-old kept marks greened by last_fetch
```

Two false-freshness bugs, one root cause:
1. **marks (and attendance) read the shared `users.last_fetch`.** That column is the sync's own commit
   time, so a sync that preserves a payload advanced the label while the payload did not — the exact lie
   this family exists to kill.
2. **`label()` returned `valid_empty` before it looked at age.** A recognized zero-dues page stayed
   `valid_empty` forever, whether it was 2 minutes or 2 months old.

Same probe at this head (`FAILS: none`): `old-valid-empty label: stale`; `kept marks -> fresh=0 stale=0`
(the hand-built row has no clock, so `unknown` — never `fresh`).

## What changed

- **m023 `users.feature_clocks_json`** (`TEXT NOT NULL DEFAULT '{}'`): the per-feature materialization
  clock, `{"attendance_json": ts, "marks_json": ts, "portal_fees_json": ts}`. `persist_sync` stamps a
  column ONLY when `_advanced()` says the payload came from this fetch — the same tests
  `_merge_fetch_result` uses to prefer fresh over stored. A kept column keeps its old clock, so a
  preserved feature can never be stamped with this sync's time. Rows written before the migration carry
  `{}` and report `unknown`; nothing is backfilled from a guess. `write_user_sync(clocks_json=None)` (a
  seed or backfill) leaves the column alone.
- **`feature_freshness.label()` checks AGE FIRST**, then returns `valid_empty` only while the answer is
  young. Aged empty -> `stale`; no clock -> `unknown`, empty or not.
- **Attendance is dated by its clock, not by the reporting period.** `_anchor_ts` is deleted: `period`
  ("Nov / 2026") says which month the portal's hours cover, never when we fetched them. A January period
  on a row synced now is `fresh`; a December-2099 period on a row fetched 3 h ago is `stale`.
- **Fees: required ops limit the aggregate.** An op with no stored data contributed nothing, so it cannot
  limit the tab; a contributing op that is old does. The aggregate is `op_ts` (the OLDEST contributor),
  not `max()` — `max()` let one fresh op hide a three-day-old one. The portal fee page's own clock counts
  as a contributor; when it is 0 on an older row, the tab is `unknown` rather than green.
- **Timetable keys on `getTimetableGrid` alone** — the backup renders from the grid, and the legend is an
  optional name lookup, so requiring it labelled a visibly-served backup as `missing`.
- **Refresh-outcome ownership: this PR owns it.** `onesrm_refresh_total{feature_group,outcome}` is
  recorded once per accepted attempt at the journey's terminal boundary — `cached`, `failed`,
  `refused` (before any portal work) or `fresh`/`partial` — where `partial` is read from
  `persist_sync`'s returned `preserved` list (a keep for attendance or marks). `feat/obs-login-portal`
  is abandoned work, so there is no second recorder to collide with: one series, one owner.
- `scope_result` / `scope_breakup_result` stay separate (a failed method-45 pass never claims the run).

## Verification

| Check | Result |
|---|---|
| `tests/unit/test_feature_freshness.py` | **19/19** (was 12/12 over 7 cases) |
| `test_metrics`, `test_db_layer`, `test_app_factory` | pass |
| `test_scope_client`, `test_scope_sync_backoff`, `test_scope_only_mode`, `test_scope_fees` | pass |
| `test_feedback`, `test_marks_view`, `test_sync_cache`, `test_auto_sync`, `test_fault_handling` | pass |
| `test_data_state_route`, `test_exporter_contract`, `test_observability_assets`, `test_account_delete` | pass |
| `scripts/check_docs.py` | 14/14 (README migration count 21 -> 22, schema 22 -> 23) |
| `bash scripts/gates.sh --fast` | green |
| `git diff --quiet origin/dev -- scope_sdk` | clean (vendored SDK untouched) |

The suite drives the real routes: `POST /api/refresh` with a stubbed portal, `GET /api/attendance`,
`GET /api/marks/island`, `GET /api/fees`, and `panel_data` (the ONE view model the pages and the
`/api/<panel>` feeds share). Cases: fresh attendance + kept marks, kept marks vs fresh attendance, a row
with no clock, period-vs-materialization in both directions, recognized zero young/aged/undatable,
required fee ops limiting, portal failure over a fresh SCOPE fallback, cohort safety, zero-success run,
stopped commit, breakup failure, unreadable response, missing everywhere, closed vocabulary, TTL parity.

## Rollout / compatibility

- Migration 23 is ALTER-only and idempotent (`duplicate column name` swallowed), the m018/m020 shape. An
  older app boots fine on a DB written by this one (it ignores an extra column).
- **Existing accounts read `unknown` for attendance / marks / fees until their next sync actually writes
  that payload.** That is the intended answer when no trustworthy clock exists; the first sync that lands
  fresh data stamps it.
- No version bump (`VERSION` / `pyproject.toml` / `uv.lock`) on a feature branch.
- No other branch is needed for the refresh outcome: `feat/obs-login-portal` is abandoned, and its
  `persist_sync` change (returning `preserved`) is already carried here and consumed by
  `_refresh_core`.

## Not proved

Live upstream SCOPE call, real portal login, browser rendering of the fallback tabs. Every upstream call in
the suite is stubbed. The schema-upgrade drill (v22 -> v23 on a populated copy) belongs to CI's docker job
(`ci_upgrade_smoke.sh`), not this worktree.
