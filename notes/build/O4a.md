# O4a · SCOPE + fallback freshness (app level)

Base: `origin/dev` 9dfa73e68e0d6f6cc23e1b1a896346b66fc99a67 (O3 merged). Branch `feat/obs-scope-freshness`.
Worktree: `/opt/data/cache/scratch/obs-scope-freshness/wt`, own `.venv` from `uv sync --frozen`.

## Baseline (measured before any change, fixture = fabricated zz9999)
Seeded a users row with portal marks empty and a SCOPE blob (marks fresh, breakup 3 days old,
timetable grid 2 days old, legend fresh), then rendered `panel_data()` and the timetable tab:

- marks served from SCOPE fallback: `True`; timetable backup caption: `True`
- `onesrm_feature_responses_total`       absent
- `onesrm_fallback_served_total`         absent
- `onesrm_scope_result_total`            absent
- `onesrm_refresh_total`                 absent
- `onesrm_operation_total`               absent
- `onesrm_scope_op_total` / `_calls_total`  absent (no SCOPE run in the render)
- `onesrm_sync_total`                   absent (no sync in the render)

SCOPE run on the same fixture (1 op ok, 1 transport, several permanent faults):
`{'ok': 1, 'skipped': 4, 'fresh': 2, 'ops': 9, 'aborted': True}`, `scope_fetched_at` did NOT advance
(the correct existing behavior) but **nothing exposed it** - no result series, so an operator could
not tell an aborted run from a committed one.

Conclusion: the portal/SCOPE fallback decision and the run result existed only as booleans inside
one request; no series recorded which source was served or how fresh it was.

## After (same fixture)
`panel_data()` now emits per feature (bounded vocabulary, see `app/feature_freshness.py`):
- `onesrm_feature_responses_total{feature="marks",freshness="fresh"}` (fallback data older than
  the TTL -> `stale`; nothing stored -> `missing`)
- `onesrm_fallback_served_total{feature="marks",source="scope"}` (portal rows -> `source="portal"`)
- `onesrm_scope_result_total{result=...}` once per SCOPE run: `committed|partial|aborted|auth|
  transport|decode|cache|disabled`
- `onesrm_scope_breakup_result_total{result=...}` for the method-45 pass, separate from the run
- `onesrm_refresh_total{feature_group="portal",outcome=...}`: `fresh|cached|partial|refused|failed`
  once per accepted refresh attempt, at its terminal boundary.

Freshness is derived from timestamps the durable payload already carries (`scope_json[op].ts`,
`users.last_fetch`, `timetable_groups.tt_fetched_at`), so no label can advance unless that payload
advanced. No new persisted state, therefore no migration: registry stays at 22, schema 22 is
unchanged, and the pre-change app boots on a DB written by this app (no schema change at all).

## Terminal boundary (proved, not asserted)
The refresh outcome is read from `_merge_fetch_result`'s own `preserved` list, which
`persist_sync` now returns. Guessing from the fetch result alone was wrong: a hot sync always
"keeps" the cold pages it never asked for, so every refresh looked partial. Two checks in the
suite drive the real `POST /api/refresh` with a stubbed portal:
- portal failure -> exactly one `onesrm_refresh_total{outcome="failed"}` (HTTP >= 500, no `fresh`)
- stored marks + empty marks answer -> one `partial`; a complete answer -> `fresh`

## Golden
`capture_golden.py` regenerated `tests/golden/v3/metrics.json` and
`tests/golden/v3/api/internal_metrics.json` (12 added exposition lines, +801 API bytes).
`capture_golden.sh --check --no-screens` reports no drift at 6d65749a.

## Verification summary (head 6d65749a)
- `test_feature_freshness` 12/12, `test_scope_client` 31/31, `test_feedback` 108/108,
  `test_scope_fees` 25/25, `test_metrics` 12/12, plus `test_exporter_contract`,
  `test_observability_assets`, `test_marks_view`, `test_scope_sync_backoff`,
  `test_scope_only_mode`, `test_sync_cache`, `test_db_layer`, `test_fault_handling`,
  `test_auto_sync`, `test_app_factory`, `test_data_state_route`, `test_audit_findings` - all exit 0.
- `gates.sh --fast` -> GATES GREEN. `git diff --quiet origin/dev -- scope_sdk` -> clean.
- CI 19/19 pass, `mergeStateStatus` CLEAN.

## Not proved
Live upstream SCOPE call, real portal login, browser rendering of the fallback tabs.
All upstream calls in the suite are stubbed; no migration was needed, so the schema-upgrade
drill (22 -> new) does not apply.
