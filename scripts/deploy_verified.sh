#!/usr/bin/env bash
# Deploy one verified manifest using the credentials of the current Actions job.
set -euo pipefail
: "${HOST:?missing environment deploy host}"
: "${KEY:?missing environment deploy key}"
: "${HOST_KEY:?missing environment host key}"
[[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
[[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]]

if [[ "$GITHUB_REF" == refs/heads/dev ]]; then
  current=$(git ls-remote "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY" "$GITHUB_REF")
  if [[ "${current%%[[:space:]]*}" != "$GITHUB_SHA" ]]; then
    echo "::notice::A newer integration commit superseded this staging deploy."
    exit 0
  fi
fi

credentials=$(mktemp -d)
trap 'rm -rf "$credentials"' EXIT
umask 077
printf '%s\n' "$KEY" > "$credentials/key"
printf '%s\n' "$HOST_KEY" > "$credentials/known_hosts"
reply=$(ssh -T -i "$credentials/key" -o BatchMode=yes -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=yes -o HostKeyAlias=onesrm-vps \
  -o UserKnownHostsFile="$credentials/known_hosts" -o ConnectTimeout=15 \
  -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
  "ubuntu@$HOST" "deploy $DIGEST $GITHUB_SHA $VERSION")
[[ "$reply" == "verified $TARGET $DIGEST $GITHUB_SHA $VERSION" ]]
printf '%s\n' "$reply" >> "$GITHUB_STEP_SUMMARY"
