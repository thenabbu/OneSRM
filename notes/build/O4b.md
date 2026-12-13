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

(checkpoint — implementation and after-numbers filled in below as they land)
