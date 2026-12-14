#!/usr/bin/env bash
# The required gate runs on GitHub Actions. This reads the PR for local HEAD.
set -euo pipefail
exec python3 "$(dirname "$0")/hosted_gates.py" "$@"
