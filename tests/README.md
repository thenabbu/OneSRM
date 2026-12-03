# OpenSRM test suite

OpenSRM uses pytest. Tests are collected automatically from `tests/unit` and
`tests/e2e`; there is no hand-maintained list of test files in CI, `just`, or
these docs.

## Commands

```bash
just setup                 # locked Python + Node dependencies
just check                 # ruff, static gates, pytest unit/integration, web tests
just e2e                   # local-only Playwright tests
just build                 # rebuild web assets and verify committed output

# Focused runs while developing
.venv/bin/python -m pytest tests/unit -q
.venv/bin/python -m pytest tests/unit/test_healthz.py -q
.venv/bin/python -m pytest tests/unit -q -k healthz
.venv/bin/python -m pytest tests/e2e --collect-only -q
.venv/bin/python -m pytest tests/unit --collect-only -q
```

`just check` must be run from the repository root after `just setup`. CI runs
the same `just` recipes. A new test in the correct directory with the correct
marker runs in CI without editing a workflow.

## Markers and selection

Markers are declared in `pytest.ini` and `tests/conftest.py`:

- `unit`: no server, browser, or live network. Runs in `just check`.
- `integration`: local database/filesystem integration. Runs in `just check`.
- `e2e`: local browser end-to-end test. Runs in `just e2e`.
- `browser`: drives Playwright. Runs in `just e2e`.
- `slow`: long-running local check. It must not require the live portal.
- `live_portal`: needs the real SRM portal. Excluded by default and refused
  unless `OPENSRM_LIVE_PORTAL=1` is also set. Never run in ordinary CI.

`just check` runs `-m "not live_portal"` over `tests/unit`.
`just e2e` runs `-m "e2e and not live_portal"` over `tests/e2e`.
Both commands fail when the required selection collects zero tests or when
pytest reports an unexpected skip.

## Fixtures and isolation

`tests/conftest.py` is the shared setup layer:

- Every test gets a fresh temporary `DATA_DIR` and a migrated SQLite database.
- `OCR_PREWARM=0` keeps model startup out of tests.
- Feature environment variables are cleared before each test.
- The app module is rebound to the test's data directory. Callers use the
  `app` fixture instead of importing a pre-booted global.
- In-memory rate-limit and portal state is reset between tests.
- `tests/e2e/conftest.py` owns browser server fixtures. It picks free ports,
  starts gunicorn, waits for readiness, and terminates child processes on
  success or failure.

Rules:

- Do not create a database, start a server, mutate environment variables, or
  open a network connection at module import time.
- Do not call `sys.exit()`, `exit()`, or `asyncio.run(main())` as a test runner.
- Do not write a test that shells out to another `test_*.py` file. Convert the
  assertions into pytest tests or parameterized cases.
- Do not read a developer's `.env`, existing database, fixed port, or shell
  state. Use the fixtures and `monkeypatch`.
- Do not use `pytest.skip` to hide a failure. A documented environmental skip
  needs an explicit reason and must be excluded from ordinary CI.
- Keep fabricated NetIDs (`zz9999`, `xx0001`, and similar) and synthetic
  records. Never commit real student data, portal captures, or credentials.

## Layout

```
tests/
├── conftest.py              # isolated DATA_DIR, app, markers, env reset
├── unit/                    # pytest unit/integration tests; no browser
├── e2e/                     # Playwright tests; fixtures own local servers
│   └── conftest.py          # free-port server fixtures and cleanup
├── fixtures/                # committed synthetic portal responses
├── golden/v3/               # current committed golden capture
├── _seed.py                 # synthetic user/timetable seed helpers
├── _scope_fixture.py        # synthetic SCOPE payloads
├── _canary_stub_app.py      # local canary server helper
└── README.md                # this file
```

The old `_dut` suffix still marks browser flows. Browser tests are real pytest
tests, not standalone scripts. `test_login_guide_server.py` is the only
live-portal test: it performs real login attempts, so it is marked
`live_portal` and is not part of `just e2e` or CI.

The former standalone drivers are pytest suites too: `test_a11y.py` (axe plus
the keyboard/focus walk), `test_stress.py` (slow, flaky and reload legs), and
`test_offline_proof.py` (route paint, offline reload, logout wipe and the
no-PII shell). The offline suite runs chromium by default; set
`OPENSRM_E2E_ENGINES=chromium,webkit,firefox` to widen it. That is a browser
matrix, not a test list.

## Counts

Counts change as coverage changes. Derive them from pytest instead of writing
them into docs:

```bash
.venv/bin/python -m pytest tests/unit --collect-only -q
.venv/bin/python -m pytest tests/e2e --collect-only -q
```

`docs/revamp/evidence/phase-0/` records the migration's before/after inventory,
the old-file to pytest mapping, and the collected counts used for the Phase 0
verdict.