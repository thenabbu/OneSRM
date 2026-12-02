#!/usr/bin/env bash
# Put a screenshot in a PR or issue body without adding bytes to the clone.
#
# A committed image is permanent: deleting the file later leaves the blob in
# history, so every clone keeps paying for it. Evidence images therefore live on
# the rolling `assets` release, and the body links the download URL.
#
#   scripts/pr_image.sh shot.png more.png
#
# Prints one markdown line per file. Paste those into the PR body.
set -euo pipefail
[ $# -ge 1 ] || { echo "usage: $0 <image> [more images...]" >&2; exit 2; }
TAG=assets
repo=$(gh repo view --json nameWithOwner -q .nameWithOwner)
gh release view "$TAG" >/dev/null 2>&1 ||
  gh release create "$TAG" --latest=false --title "PR and issue image host" \
    --notes "Screenshots linked from PR and issue bodies. Not app assets: nothing here is committed or shipped." >/dev/null
for f in "$@"; do
  name=$(basename "$f")
  gh release upload "$TAG" "$f" --clobber >/dev/null
  printf '![%s](https://github.com/%s/releases/download/%s/%s)\n' "${name%.*}" "$repo" "$TAG" "$name"
done
