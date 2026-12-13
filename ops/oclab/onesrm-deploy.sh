#!/usr/bin/env bash
# onesrm-deploy - the ONLY thing the CI deploy key may run on this box.
#
# Installed in ubuntu's authorized_keys as:
#   restrict,command="/usr/local/bin/onesrm-deploy" ssh-ed25519 AAAA... gha-deploy
#
# `restrict` disables pty, agent/port/X11 forwarding and ~/.ssh/rc; `command=`
# makes sshd run this script instead of whatever the client asked for, with the
# client's request in $SSH_ORIGINAL_COMMAND. The key therefore cannot get a
# shell, cannot scp, and cannot run anything not implemented below - which is
# the point, because the box's docker group is effectively root.
#
# This repo copy IS the source of truth. The host copy is installed from it (see
# ops/oclab/README.md); edit here, then install, never the other way round.
#
# Verbs:
#   status           print the deployed tag + the running image's revision
#   verify           check healthz, /login and HSTS through the live edge
#   tenants          list every hostname this node serves and its upstream
#   deploy <x.y.z>   run scripts/deploy_gated.sh from that release tag
#   deploy-dev <sha> pull ghcr.io/thenabbu/onesrm:dev-<sha>, recreate ONLY the
#                    onesrm-dev service (staging, srm-dev.200871.xyz), then
#                    check healthz, /login and HSTS on staging
#   obs-apply <sha>  activate the observability config bundle committed at
#                    <sha> (config only: recreates ONLY prometheus,
#                    alertmanager and grafana; never the app, never a volume)
#
# The deployer is fetched from the repo AT THE RELEASE TAG rather than kept on
# this box: a stale local copy is exactly how the lab's compose file drifted
# and made rollback silently stop working.
set -euo pipefail

ENVF=/docker/onesrm/.env
HEALTH_URL=https://srm.200871.xyz/healthz
PUBLIC_URL=https://srm.200871.xyz
DEV_HEALTH_URL=https://srm-dev.200871.xyz/healthz
DEV_PUBLIC_URL=https://srm-dev.200871.xyz
SNAP_DIR=/docker/onesrm/snapshots
REPO=thenabbu/OneSRM

read -r -a ARGS <<< "${SSH_ORIGINAL_COMMAND:-}"
VERB=${ARGS[0]:-}

deployed_tag() {
  local t
  t=$(grep -E '^ONESRM_TAG=' "$ENVF" 2>/dev/null | cut -d= -f2- || true)
  printf '%s' "${t:-unknown}"
}

running_revision() {
  docker inspect onesrm --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' 2>/dev/null || true
}

# The live edge, checked from the box's own egress. Cloudflare challenges
# GitHub's runner egress (403 "Just a moment"), so a runner-side curl cannot see
# the site even when it is healthy. Box -> Cloudflare -> box is not challenged
# and is still the real public route.
edge_checks() {  # $1 = health url, $2 = public url, $3 = label
  local health=$1 public=$2 label=$3 ok=0 code login hdr
  for i in $(seq 1 20); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$health" || echo 000)
    [ "$code" = 200 ] && { ok=1; echo "healthz 200"; break; }
    echo "attempt $i: /healthz -> $code"
    sleep 6
  done
  [ "$ok" = 1 ] || { echo "$label /healthz never returned 200" >&2; exit 1; }

  login=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$public/login" || echo 000)
  echo "/login -> $login"
  [ "$login" = 200 ] || { echo "$label /login returned $login" >&2; exit 1; }

  # HSTS is emitted only from inside _behind_cf(), so its presence proves
  # CF_EDGE_SECRET still matches what Caddy injects. A 200 alone does not: a
  # wrong secret still serves pages, just without Secure cookies.
  # Capture the headers, then grep the FILE. Never pipe curl into grep -q:
  # grep exits on the first match, curl then dies of SIGPIPE, and pipefail
  # turns a successful match into a failed pipeline.
  hdr=$(mktemp)
  curl -sD "$hdr" -o /dev/null --max-time 15 "$health" || true
  if grep -qi '^strict-transport-security' "$hdr"; then
    echo "HSTS present (the app still trusts the edge secret)"
  else
    echo "HSTS missing on $label - the app no longer trusts the edge secret" >&2
    rm -f "$hdr"
    exit 1
  fi
  rm -f "$hdr"
}

case "$VERB" in
  status)
    echo "deployed=$(deployed_tag)"
    echo "revision=$(running_revision)"
    ;;
  verify)
    edge_checks "$HEALTH_URL" "$PUBLIC_URL" production
    ;;
  tenants)
    # What this node serves. Reads the ingress directory rather than a list kept
    # somewhere else - the Caddyfile is the source of truth, so this cannot drift.
    for f in /docker/caddy/sites/*.caddy; do
      [ -f "$f" ] || continue
      HOSTS=$(grep -E '^[a-z0-9.-]+(,[[:space:]]*[a-z0-9.-]+)*[[:space:]]*\{' "$f" | head -1 | tr -d ' {')
      [ -n "$HOSTS" ] || continue
      printf '%s -> %s\n' "$HOSTS" "$(grep -oE 'reverse_proxy [^ {]+' "$f" | head -1 | cut -d' ' -f2)"
    done
    ;;
  deploy)
    TAG=${ARGS[1]:-}
    if ! [[ "$TAG" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      echo "refused: '$TAG' is not a version number" >&2
      exit 2
    fi
    if [ "$(deployed_tag)" = "$TAG" ]; then
      echo "already on $TAG - nothing to do"
      exit 0
    fi
    D=$(mktemp -d)
    trap 'rm -rf "$D"' EXIT
    curl -fsSL --max-time 30 \
      "https://raw.githubusercontent.com/$REPO/v$TAG/scripts/deploy_gated.sh" \
      -o "$D/deploy_gated.sh" \
      || { echo "could not fetch the deployer for v$TAG" >&2; exit 1; }
    COMPOSE_DIR=/docker/onesrm \
    HEALTH_URL="$HEALTH_URL" \
    PUBLIC_URL="$PUBLIC_URL" \
    SNAP_DIR="$SNAP_DIR" \
      bash "$D/deploy_gated.sh" "$TAG"
    ;;
  deploy-dev)
    # Staging, from an image the dev build already published. No snapshot and no
    # rollback: a staging build is disposable, prod is not.
    SHA=${ARGS[1]:-}
    if [ -z "${SHA:-}" ]; then
      echo "usage: deploy-dev <short-sha>" >&2
      exit 2
    fi
    if ! [[ "$SHA" =~ ^[0-9a-f]{7,40}$ ]]; then
      echo "refused: '$SHA' is not a hex sha" >&2
      exit 2
    fi
    IMG="ghcr.io/thenabbu/onesrm:dev-$SHA"
    docker pull -q "$IMG" || { echo "no such image: $IMG" >&2; exit 1; }
    # onesrm-dev still runs the local tag the compose file names. Re-point the
    # local name at the pulled digest rather than editing the shared compose
    # file: one less thing that a prod deploy could accidentally reconcile.
    docker tag "$IMG" onesrm:preact-dev
    # --no-deps and ONE service name, always: `up -d` without them reconciles
    # the whole project, and prod lives in the same compose file with the same
    # .env, so it would be recreated from ONESRM_TAG.
    cd /docker/onesrm
    docker compose up -d --no-deps onesrm-dev
    echo "deployed=$SHA"
    echo "waiting for staging to answer..."
    # Same proof prod demands. /healthz alone shipped a broken login page once:
    # the process was up and the page 500'd.
    edge_checks "$DEV_HEALTH_URL" "$DEV_PUBLIC_URL" staging
    ;;
  obs-apply)
    SHA=${ARGS[1]:-}
    if [ -z "${SHA:-}" ]; then
      echo "usage: obs-apply <commit-sha>" >&2
      exit 2
    fi
    if ! [[ "$SHA" =~ ^[0-9a-f]{7,40}$ ]]; then
      echo "refused: '$SHA' is not a hex sha" >&2
      exit 2
    fi
    APPLY=/usr/local/bin/onesrm-obs-apply.sh
    if [ ! -x "$APPLY" ]; then
      echo "refused: $APPLY is not installed (see ops/oclab/README.md)" >&2
      exit 1
    fi
    exec "$APPLY" "$SHA"
    ;;
  *)
    echo "refused: unknown verb '${VERB}'" >&2
    exit 2
    ;;
esac
