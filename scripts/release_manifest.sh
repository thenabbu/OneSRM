#!/usr/bin/env bash
set -euo pipefail
IMAGE=ghcr.io/thenabbu/onesrm

digest_of() {
  docker buildx imagetools inspect "$1" --format '{{.Manifest.Digest}}'
}

case "${1:-}" in
  candidate)
    inputs=()
    for arch in amd64 arm64; do
      read -r digest < "digests/$arch"
      [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
      inputs+=("$IMAGE@$digest")
      docker buildx imagetools inspect --raw "$IMAGE@$digest" > "digests/$arch.json"
    done
    candidate="$IMAGE:candidate-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
    docker buildx imagetools create -t "$candidate" "${inputs[@]}"
    digest=$(digest_of "$candidate")
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
    docker buildx imagetools inspect --raw "$IMAGE@$digest" > index.json

    python3 - "$IMAGE@$digest" <<'PY'
import json
import os
from pathlib import Path
import sys

def platforms(path):
    manifests = json.loads(Path(path).read_text())["manifests"]
    return [(item["platform"]["architecture"], item["digest"]) for item in manifests
            if item.get("platform", {}).get("os") == "linux"]

expected = sorted(platforms("digests/amd64.json") + platforms("digests/arm64.json"))
if [arch for arch, _ in expected] != ["amd64", "arm64"] or sorted(platforms("index.json")) != expected:
    sys.exit("The candidate index does not contain exactly the verified Linux platform digests")
record = {
    "image": sys.argv[1],
    "platforms": dict(expected),
    "revision": os.environ["GITHUB_SHA"],
    "version": os.environ["VERSION"],
    "run": f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}",
}
Path("release.json").write_text(json.dumps(record, indent=2) + "\n")
PY
    printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
    printf '### Candidate\n\n`%s@%s` from `%s`\n' "$IMAGE" "$digest" "$GITHUB_SHA" >> "$GITHUB_STEP_SUMMARY"
    ;;
  publish)
    version=$(jq -er .version release.json)
    ref=$(jq -er .image release.json)
    revision=$(jq -er .revision release.json)
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
    [[ "$revision" == "$GITHUB_SHA" ]]
    [[ "${ref#"$IMAGE"@}" =~ ^sha256:[0-9a-f]{64}$ ]]
    tag="v$version"
    expected="${ref#*@}"

    if prior=$(digest_of "$IMAGE:$version" 2>registry-error.txt); then
      [[ "$prior" == "$expected" ]] || { echo "Version $version already names another digest"; exit 1; }
    elif grep -qiE 'not found|manifest unknown' registry-error.txt; then
      docker buildx imagetools create -t "$IMAGE:$version" "$ref"
    else
      cat registry-error.txt >&2
      exit 1
    fi
    [[ "$(digest_of "$IMAGE:$version")" == "$expected" ]]

    previous=$(git tag --merged "$revision" -l 'v[0-9]*' | grep -Fxv "$tag" | sort -V | tail -1 || true)
    if [[ -n "$previous" ]]; then
      python3 scripts/release_notes.py --from "$previous" --to "$revision" --title "$tag" --out notes.md
    else
      printf '## %s\n' "$tag" > notes.md
    fi
    printf '\nImage: `%s`\n\nSource: `%s`\n' "$ref" "$revision" >> notes.md

    # List releases and tags via the API so an unavailable API cannot look like an absent release.
    export GH_REPO="$GITHUB_REPOSITORY"
    releases=$(gh api --paginate --slurp "repos/$GH_REPO/releases")
    existing=$(jq -r --arg tag "$tag" '[.[][] | select(.tag_name == $tag)][0] | if . == null then "absent" elif .draft then "draft" else "published" end' <<< "$releases")
    if [[ "$existing" == absent ]]; then
      git_ref=$(gh api "repos/$GH_REPO/git/matching-refs/tags/$tag" --jq ".[] | select(.ref == \"refs/tags/$tag\") | .object.sha")
      [[ -z "$git_ref" || "$git_ref" == "$revision" ]] || { echo "Git tag exists at a different revision"; exit 1; }
      gh release create "$tag" --draft --target "$revision" --title "$tag" --notes-file notes.md
    fi
    if [[ "$existing" != published ]]; then
      [[ "$(gh release view "$tag" --json targetCommitish --jq .targetCommitish)" == "$revision" ]] || {
        echo "Release draft already targets another revision"; exit 1;
      }
      gh release upload "$tag" release.json --clobber
      gh release edit "$tag" --draft=false --latest
    else
      gh release download "$tag" -p release.json -O existing.json
      jq -e --arg revision "$revision" --arg ref "$ref" '.revision == $revision and .image == $ref' existing.json >/dev/null
    fi
    docker buildx imagetools create -t "$IMAGE:latest" "$ref"
    [[ "$(digest_of "$IMAGE:latest")" == "$expected" ]]
    printf '### Released %s\n\n`%s`\n' "$tag" "$ref" >> "$GITHUB_STEP_SUMMARY"
    ;;
  *) echo "usage: $0 candidate|publish" >&2; exit 2 ;;
esac
