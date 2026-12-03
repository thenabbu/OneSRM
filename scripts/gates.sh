#!/bin/bash
# Compatibility wrapper. The single source of truth is the root justfile.
# The old script derived test lists out of CI; CI now discovers tests with
# pytest, so there is no second suite list to maintain here.
set -euo pipefail
cd "$(dirname "$0")/.."

JUST=(just)
if ! command -v just >/dev/null 2>&1; then
  if command -v uvx >/dev/null 2>&1; then
    JUST=(uvx --from rust-just just)
  else
    echo "gates.sh: 'just' is required (https://just.systems)" >&2
    exit 2
  fi
fi

case "${1:-}" in
  --fast)
    "${JUST[@]}" check
    ;;
  --list)
# no-op
    echo "just check  # lint + static gates + pytest unit/integration + web"
    echo "just e2e    # pytest browser/e2e (local servers only)"
    echo "just build  # web build and committed-output check"
    ;;
  "")
    "${JUST[@]}" check
    "${JUST[@]}" e2e
    ;;
  *)
    echo "gates.sh: unknown argument '$1' (use --fast, --list, or no argument)" >&2
    exit 2
    ;;
esac
