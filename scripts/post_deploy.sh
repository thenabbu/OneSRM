#!/usr/bin/env bash
# Compare the running production image with the corresponding GitHub Release.
set -euo pipefail
tag=${1:?usage: scripts/post_deploy.sh vX.Y.Z}
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
record=$(gh release download "$tag" --repo thenabbu/OneSRM --pattern release.json --output -)
status=$(ssh -T oracle /usr/local/bin/onesrm-delivery local production status)
jq -e --arg tag "$tag" --argjson status "$status" '
  $status.pending == null and
  .version == ($tag | ltrimstr("v")) and
  .image == $status.verified.ref and
  .revision == $status.verified.revision and
  $status.verified.id == $status.running_id
' <<< "$record" > /dev/null
jq -r '"Verified production " + .version + " " + .image + " " + .revision' <<< "$record"
