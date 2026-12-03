# Phase 0 — Quality baseline, standard test runner, repository hygiene

**Verdict:** COMPLETE

## Identity

| Field | Value |
|---|---|
| Base branch | `dev` |
| Base SHA | `3a1c47c8868e2aee9b0791150ae3915792f0966c` |
| Working branch | `revamp/phase-0-quality-baseline` |
| Head SHA (verified) | `374afd2` |
| PR | https://github.com/thenabbu/OpenSRM/pull/333 |
| CI run | https://github.com/thenabbu/OpenSRM/actions/runs/47102042835 |

The commit after `374afd2` only edits this evidence file. The verified code
head is `374afd2`; all six CI jobs passed there.

## Outcome

A fresh checkout has one documented setup command and one documented check
command. Python tests are collected and run by pytest. Ruff checks the whole
repository. CI does not enumerate test files. The dead VAPID regression test
runs in CI. Non-ASCII password attempts return 401, never 500. Stale root and
process artifacts are archived. Application behavior is unchanged apart from
the two named bug fixes.

## Criterion-by-criterion

| # | Criterion | Implementation | Verification | Result |
|---|---|---|---|---|
| A | Baseline inventory recorded | "Baseline" below | commands below | PASS |
| B1 | `just setup` works, locked, fails on stale lockfile | `justfile` setup | `just setup` | PASS |
| B2 | `just check` runs non-browser, non-live checks | `justfile` check/check-unit/check-web | `just check` | PASS |
| B3 | `just e2e` runs hermetic browser tests | `justfile` e2e, `tests/e2e/conftest.py` | `just e2e` | PASS |
| B4 | `just build` rebuilds and verifies committed output | `justfile` build | `just build` | PASS |
| B5 | Every recipe propagates failure | no `|| true` outside cleanup traps | inspect justfile | PASS |
| B6 | `gates.sh` is a wrapper only | `scripts/gates.sh` delegates to just | `gates.sh --list` | PASS |
| C1 | `ruff check .` exits 0, no blanket excludes | full-repo config + fixes | `ruff check .` | PASS |
| C2 | No unsafe auto-fixes silently | only import-order fixes | `git diff` | PASS |
| D1 | pytest collects tests/unit and tests/e2e | `pytest.ini`, `tests/conftest.py` | `pytest --collect-only -q` | PASS |
| D2 | Markers unit/integration/e2e/browser/live_portal/slow | `tests/conftest.py` `pytest_configure` | `--strict-markers` run | PASS |
| D3 | live_portal excluded unless env opts in | marker + `pytest_runtest_setup` | 9 deselected | PASS |
| D4 | Every test has isolated DATA_DIR | autouse `isolated_data_dir` fixture | suite green | PASS |
| D5 | No import-time DB/server/env/network | fixtures are lazy | audit + suite | PASS |
| D6 | No `sys.exit`/`asyncio.run(main())` test runners | drivers converted/deleted | `grep -R sys.exit tests` | PASS |
| D7 | No subprocess wrapper around old test script | converted to pytest | inspect tests | PASS |
| D8 | Browser fixtures free port + teardown | `tests/e2e/conftest.py` | `just e2e` | PASS |
| D9 | Every old assertion's intent preserved | `mapping.md` | 1654 collected vs 1458 old | PASS |
| E1 | CI uses small number of pytest commands | `.github/workflows/tests.yml` | actionlint + PR CI | PASS (local) |
| E2 | No test-file list in YAML/AGENTS/gates | grep | PASS |
| E3 | Fast checks separated from e2e/docker | unit/e2e/vision/docker/web jobs | workflow | PASS |
| E4 | New test runs with no workflow edit | dummy-test demo | 1158 -> 1159 -> 1158 | PASS |
| E5 | check_docs does not enforce old list | D8/D9/D10 rewritten | `check_docs.py` 14/14 | PASS |
| E6 | CI fails on zero collection | recipe count guard | justfile lines 38-40 | PASS |
| E7 | CI fails on unexpected skips | recipe grep; suite has zero skips | `just check`/`e2e` | PASS |
| F1 | VAPID regression test real and in CI | `test_push_send.py::test_subject_bare_email_is_prefixed` | node id + red proof | PASS |
| F2 | Non-ASCII password returns 401, never 500 | `app/routes_sync.py` UTF-8 bytes compare | 4 tests + red proof | PASS |
| G1 | tests/README matches reality | rewritten | read | PASS |
| G2 | AGENTS primary commands are just | AGENTS.md | read | PASS |
| G3 | FINAL_REPORT archived under docs/history | `git mv` | path exists | PASS |
| G4 | tests/golden/v2 removed when unreferenced | deleted | reference search | PASS |
| G5 | cache/probe/probe.py moved | `scripts/probe_refresh.py` | path exists | PASS |
| G6 | Incident/security evidence kept | only stale branch artifacts moved | review | PASS |
| H1 | Application boots + authenticated render | `just smoke` | 200 transcript | PASS |
| H2 | No unrelated app refactor | only `app/routes_sync.py` changed | `git diff` | PASS |
| H3 | CI green on PR incl Docker/web | PR CI | PASS, all 6 jobs |
| H4 | Clean-checkout verification | `just clean-checkout-check` | PASS, exit 0 |
| H5 | Evidence contains no real student data | synthetic IDs only | review | PASS |

## Baseline (base commit `3a1c47c`, before any change)

- Test files: **66** in `tests/unit`, **35** in `tests/e2e`.
- Meaningful `check(...)` call sites: **857** unit + **545** e2e scripts + about
  **56** driver rows = **1458**.
- `ruff check .`: **132 errors** (tests 122, scripts 4, cache 4, egress 2).
- `bash scripts/gates.sh --fast`: GREEN, but it scoped Ruff to `app/`, so it
  could not see the 132 errors outside it.
- CI jobs and runtime (run 46988718502): `unit` 88 s, `docker` 52 s, `web`
  26 s, `changes` 10 s, four `e2e-legs` 54-254 s, `e2e` aggregator 3 s.
  Total wall time about 4.5 minutes.

## Inventory after migration

- Test files: **67** unit + **38** e2e.
- Collected tests: **1654** (1158 unit + 496 e2e); 9 `live_portal` deselected.
  In CI's three-engine matrix the e2e collection is **498**.
- `ruff check .`: **0 errors**.
- `just check-unit`: PASS, 1158 passed, 0 skipped.
- `just e2e`: PASS, 496 passed, 9 deselected, 685 s.
- `just build`: PASS.
- `just smoke`: PASS, authenticated `GET /` 200.

## Old file -> pytest location

All 66 unit test files kept their path and became pytest modules. All 35 e2e
`test_*.py` files kept their path. The standalone drivers were converted:

| Old driver | New pytest location |
|---|---|
| `tests/e2e/a11y.py` | `tests/e2e/test_a11y.py` + `_a11y_flow.py` |
| `tests/e2e/stress.py` | `tests/e2e/test_stress.py` + `_stress_flow.py` |
| `scripts/offline_proof.sh` + `tests/e2e/route_paint.py` + `tests/e2e/offline_paint.py` | `tests/e2e/test_offline_proof.py` + `_offline_flow.py` |

Removed wrappers: `scripts/ci_e2e_http.sh`, `scripts/dut_suite.sh`,
`tests/e2e/run_push_duts.sh`, `scripts/a11y_stress.sh`. They only existed to
enumerate and run the old scripts.

`tests/e2e/test_offline_routes.py` was converted by keeping its original
52-check body and replacing the self-boot block with the `offline_server`
fixture. An earlier conversion had dropped 23 checks; that file was rebuilt
from the base revision and now runs all of them.

The full per-file mapping is in `mapping.md`.

## Bug fix 1 — dead VAPID regression test

Node ID: `tests/unit/test_push_send.py::test_subject_bare_email_is_prefixed`.

Red proof: with the normalization removed (base behavior), the test fails:

```
assert '128571614+dev@example.com' == 'mailto:128571614+dev@example.com'
```

Green proof: on this branch, `5 passed` for the four password tests plus this
one. Logs: `logs/bugfix-red.txt`, `logs/bugfix-red-detail.txt`,
`logs/bugfix-green.txt`.

## Bug fix 2 — non-ASCII password

`_scope_only_credential_check` now compares UTF-8 bytes with
`hmac.compare_digest`. On the old `str` comparison a non-ASCII password raised
`TypeError` inside the view and returned HTTP 500:

```
TypeError: comparing strings with non-ASCII characters is not supported
assert 500 == 200
```

New behavior: correct non-ASCII password -> 200; wrong non-ASCII password,
non-ASCII against an ASCII stored password, and unknown account -> 401. The
unknown-account case passed on both versions (it never reaches the compare).
Four tests in `tests/unit/test_scope_only_credentials.py`.

## Artifacts archived or deleted

- `FINAL_REPORT.md` -> `docs/history/FINAL_REPORT.md` (git mv).
- `cache/probe/probe.py` -> `scripts/probe_refresh.py` (git mv).
- `tests/golden/v2/` deleted. Executable reference search: the only matches
  are a docstring in `tests/unit/test_legacy_gone.py` and historical notes
  under `notes/` and `docs/history/`; no code, workflow, or just recipe reads
  the directory. Log: `logs/reference-search.txt`.
- `tests/golden/v3/` kept; `scripts/capture_golden.sh` still uses it.

## Commands and exit codes

| Command | Result |
|---|---|
| `ruff check .` | 0, 0 errors |
| `pytest --collect-only -q` | 0, 1654 collected / 9 deselected |
| `just check-unit` | 0, 1158 passed |
| `just e2e` | 0, 496 passed / 9 deselected |
| `just build` | 0 |
| `just smoke` | 0, authenticated render 200 |
| `python scripts/check_docs.py` | 0, 14/14 PASS |
| `actionlint .github/workflows/tests.yml` | 0 |
| `just clean-checkout-check` | 0, fresh clone: setup + check + e2e + build + smoke |

Dummy-test collection demo: before 1158, with
`tests/unit/test_dummy_phase0_probe.py` 1159, after removal 1158. No workflow
edit was made.

## Clean checkout

`just clean-checkout-check` cloned this commit into a fresh temporary path,
ran `just setup`, `just check`, `just e2e`, `just build`, and `just smoke`
there, and exited 0. The full transcript is `logs/clean-checkout.txt`.
CI run 47098152632 passed every job: `changes`, `unit`, `docker`, `e2e`,
`vision`, `web`.

## Known limitations

- The single `e2e` job takes about 11.5 minutes on chromium locally; CI runs
  three engines, so it takes longer. The 45-minute timeout is the guard.
- The last evidence-only commit is docs-only, so CI skips the heavy e2e,
  docker and vision jobs for that commit. The code commit `dc3f216` passed all
  six jobs, and the evidence commit changes no code.
- `tests/e2e/test_login_guide_server.py` performs real portal logins and stays
  deselected except with `OPENSRM_LIVE_PORTAL=1`.
- Two manual probes remain outside collection: `tests/e2e/probe_sw.py` and
  `tests/e2e/_w54c_*_probe.py`. They have no PASS/FAIL assertions and are not
  tests; CI does not run them.

## Follow-ups outside phase scope

- Phase 1: remove `_FacadeModule`, replace the hand-rolled AES.
- Split the single e2e job by marker only if wall time or diagnosis becomes a
  problem; Phase 0 §E requires discovery, not a particular job count.
