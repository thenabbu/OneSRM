# OpenSRM's one command interface.
# Prerequisites: uv, Node 22 + pnpm 9, just. Browser tests also need
# `uv run playwright install --only-shell chromium`.
set shell := ["bash", "-eu", "-o", "pipefail", "-c"]

venv := ".venv"
python := venv + "/bin/python"

default: check

# Install locked Python and Node dependencies. --locked fails when uv.lock is
# stale; pnpm --frozen-lockfile does the same for web/pnpm-lock.yaml.
setup:
    uv sync --locked --extra browser
    cd web && pnpm install --frozen-lockfile

# Run the app exactly as the README's local development command.
dev:
    DATA_DIR="${DATA_DIR:-./data}" {{python}} -m gunicorn \
        -w 1 --threads 8 -t 120 --worker-class gthread \
        -b "0.0.0.0:${PORT:-8084}" app.app:app

# Every check that needs neither a browser nor the live SRM portal.
check: check-unit check-web

# Python/static checks plus the non-browser pytest suites.
check-unit:
    #!/usr/bin/env bash
    set -euo pipefail
    uv run --locked ruff check .
    uv run --locked actionlint
    uv lock --check
    {{python}} scripts/check_architecture.py
    {{python}} scripts/check_docs.py
    {{python}} scripts/check_icons.py
    {{python}} scripts/check_css_classes.py
    {{python}} scripts/build_dashboard.py --check
    count="$({{python}} -m pytest tests/unit --collect-only -q -m unit | grep -c '::' || true)"
    echo "pytest unit collection: $count"
    [ "$count" -gt 0 ]
    {{python}} -m pytest tests/unit -q -m "not live_portal" 2>&1 | tee /tmp/opensrm-pytest-unit.log
    if grep -Eq '[0-9]+ skipped' /tmp/opensrm-pytest-unit.log; then
        echo "unexpected skipped tests" >&2
        exit 1
    fi

# TypeScript type checks and the web unit tests.
check-web:
    cd web && pnpm exec tsc --noEmit
    cd web && pnpm exec tsc -p tsconfig.design.json
    cd web && pnpm exec vitest run

# Browser/e2e suites. Each pytest fixture provisions and tears down its own
# server on a free port; the live portal suite stays excluded by pytest.ini.
e2e:
    #!/usr/bin/env bash
    set -euo pipefail
    count="$({{python}} -m pytest tests/e2e --collect-only -q -m "e2e and not live_portal" | grep -c '::' || true)"
    echo "pytest e2e collection: $count"
    [ "$count" -gt 0 ]
    {{python}} -m pytest tests/e2e -q -m "e2e and not live_portal" 2>&1 | tee /tmp/opensrm-pytest-e2e.log
    if grep -Eq '[0-9]+ skipped' /tmp/opensrm-pytest-e2e.log; then
    echo "unexpected skipped browser tests" >&2
    exit 1
    fi

# Rebuild the web assets and fail if committed output differs.
build:
    bash scripts/build-web.sh --check

# CI-only gates, exposed locally so every workflow `run:` has a repro here.
docker-smoke:
    bash scripts/ci_docker_smoke.sh

upgrade-smoke:
    bash scripts/ci_upgrade_smoke.sh

promtool:
    bash scripts/ci_promtool.sh

golden-check:
    bash scripts/capture_golden.sh --check --no-screens --out "${RUNNER_TEMP:-/tmp}/golden-ci"

vision-check:
    .venv/bin/python scripts/vision_verify.py --capture-dir "${RUNNER_TEMP:-/tmp}/golden-ci" --out "${RUNNER_TEMP:-/tmp}/vision"

web-check:
    bash scripts/ci_web.sh

# Verify this exact checkout from a fresh clone: locked install, checks,
# browser tests, build, and an authenticated boot smoke. No local env reuse.
clean-checkout-check:
    #!/usr/bin/env bash
    set -euo pipefail
    src="$(pwd)"
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    git clone --quiet --shared --no-hardlinks "$src" "$tmp/checkout"
    cd "$tmp/checkout"
    git checkout --quiet "$(git -C "$src" rev-parse HEAD)"
    uv run --locked just setup
    uv run --locked just check
    uv run --locked just e2e
    uv run --locked just build
    uv run --locked just smoke

# Boot the built app with an empty data dir and prove an authenticated page.
smoke:
    #!/usr/bin/env bash
    set -euo pipefail
    tmp="$(mktemp -d)"
    port="$({{python}} -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
    DATA_DIR="$tmp" {{python}} -m gunicorn -w 1 --threads 4 \
        -b "127.0.0.1:$port" app.app:app >"$tmp/gunicorn.log" 2>&1 &
    pid=$!
    trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; rm -rf "$tmp"' EXIT
    for _ in $(seq 1 60); do
        if curl -fsS "http://127.0.0.1:$port/login" >/dev/null; then break; fi
        sleep 1
    done
    DATA_DIR="$tmp" {{python}} scripts/smoke_authenticated.py
