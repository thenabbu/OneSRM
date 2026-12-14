#!/usr/bin/env bash
# Diff selected generated paths, including new files, without staging anything.
set -euo pipefail
index_dir=$(mktemp -d)
trap 'rm -f "$index_dir/index"; rmdir "$index_dir"' EXIT
export GIT_INDEX_FILE="$index_dir/index"
git read-tree HEAD
git add -- "$@"
git diff --cached --binary HEAD -- "$@"
