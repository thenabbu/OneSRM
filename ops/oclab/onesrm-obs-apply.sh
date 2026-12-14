#!/usr/bin/env bash
# onesrm-obs-apply - activate a versioned observability config bundle.
#
# CONFIG ONLY: it never recreates onesrm/onesrm-dev, never deletes a volume,
# and never reads, copies or prints /docker/onesrm/obs/secrets/.
#
# Installed on oclab as /usr/local/bin/onesrm-obs-apply.sh from this repo copy
# (install line in ops/oclab/README.md). The locked deploy surface runs it as:
#   SSH_ORIGINAL_COMMAND="obs-apply <sha>" /usr/local/bin/onesrm-deploy
#
# A run: download the repo tarball at <sha>, extract ops/observability/, check
# the assets, back the current config up to /docker/onesrm/obs.bak-<UTC stamp>,
# copy the new bundle in place, recreate ONLY prometheus/alertmanager/grafana,
# verify the loaded state, and roll back to the backup if any check fails.
set -euo pipefail

REPO=thenabbu/OneSRM
# Overridable so the script can be exercised against a fixture (the defaults are
# the box paths); every path below is what the box uses.
COMPOSE=${COMPOSE:-/docker/onesrm/docker-compose.yml}
OVERLAY=${OVERLAY:-/docker/onesrm/docker-compose.obs.yml}
OBS=${OBS:-/docker/onesrm/obs}
SERVICES=(prometheus alertmanager grafana)
# /api/v1/rules must show these four groups loaded.
RULE_GROUPS=(onesrm-availability onesrm-sync-health onesrm-http onesrm-storage)
# Files/dirs a bundle must carry. tests/unit/test_observability_assets.py reads
# this list and checks every path exists in the repo tree.
REQUIRED=(prometheus/prometheus.yml prometheus/rules/onesrm.yml alertmanager/alertmanager.yml grafana/provisioning grafana/dashboards/onesrm.json)

die() { echo "obs-apply: $*" >&2; exit 1; }
refuse() { echo "obs-apply: $*" >&2; exit 2; }  # usage errors, same code as onesrm-deploy
# A merged render is the only proof the fragment fits the box compose: compose
# APPENDS sequence fields, and a duplicated item fails validation at `up` time.
compose_ok() { docker compose -f "$COMPOSE" -f "$OVERLAY" config -q >/dev/null; }

# Alertmanager v0.34.1 does NOT resolve url_file at load: a missing or malformed
# secret lets the container boot and then fails every delivery, and the failure
# only shows as a notify error in the log. This is therefore the only place
# that mistake can surface before it costs a page. The check runs the pinned
# image as the container's own uid against the same mount the container gets.
AM_IMG=$(awk '/^[[:space:]]*image: prom\/alertmanager:/{print $2; exit}' "$OVERLAY" 2>/dev/null || true)

check_secret() {  # $1 = file name; 0 = present and usable, 1 = absent
  local f="$OBS/secrets/$1"
  [ -e "$f" ] || return 1
  [ -f "$f" ] || die "secrets/$1 is not a regular file (docker creates a directory when a bind source is missing) — remove it and write the URL"
  [ -s "$f" ] || die "secrets/$1 is empty, so that delivery goes nowhere"
  grep -Eq '^https?://[^[:space:]]+$' "$f" \
    || die "secrets/$1 is not one http(s) URL (one line, no quotes, no whitespace)"
  [ -n "$AM_IMG" ] || die "no alertmanager image pin in $OVERLAY"
  docker run --rm --user 65534:65534 -v "$OBS/secrets:/etc/alertmanager/secrets:ro" \
    --entrypoint /bin/sh "$AM_IMG" -c "test -r /etc/alertmanager/secrets/$1" \
    || die "secrets/$1 is not readable by uid 65534 (the user Alertmanager runs as); chown it, runbook step 4"
  return 0
}

check_heartbeat() {
  # App alerts first: when this one is broken, EVERY page is silent.
  check_secret ntfy_url || die "secrets/ntfy_url is missing; app alert delivery would fail silently"
  if check_secret watchdog_url; then
    echo "obs-apply: heartbeat: ENABLED (watchdog_url present, readable by uid 65534)"
  else
    echo "obs-apply: heartbeat: DISABLED (no secrets/watchdog_url)"
    echo "obs-apply:   Watchdog dead-man coverage is OFF; app alerts are unaffected."
    echo "obs-apply:   Enable with the missed-ping URL in $OBS/secrets/watchdog_url (600, uid 65534)."
  fi
}

if [ "${1:-}" = "--check" ]; then
  [ -f "$COMPOSE" ] || die "missing $COMPOSE"
  [ -f "$OVERLAY" ] || die "missing $OVERLAY (install it from ops/oclab/obs/)"
  [ -d "$OBS" ] || die "missing $OBS"
  compose_ok || die "the overlay does not merge with $COMPOSE"
  check_heartbeat
  echo "obs-apply: check ok"
  exit 0
fi

SHA=${1:-}
[ -n "$SHA" ] || refuse "usage: onesrm-obs-apply.sh <commit-sha>"
[[ "$SHA" =~ ^[0-9a-f]{7,40}$ ]] || refuse "refused: '$SHA' is not a hex sha"
[ -f "$COMPOSE" ] || die "missing $COMPOSE"
[ -f "$OVERLAY" ] || die "missing $OVERLAY (install it from ops/oclab/obs/)"
[ -d "$OBS" ] || die "missing $OBS"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

echo "obs-apply: fetching $REPO at $SHA"
curl -fsSL --max-time 60 "https://codeload.github.com/$REPO/tar.gz/$SHA" -o "$TMP/repo.tgz" \
  || die "could not download the tarball for $SHA"
# ONLY ops/observability/ is extracted; the rest of the tarball is discarded.
tar -xzf "$TMP/repo.tgz" -C "$TMP" --wildcards '*/ops/observability/*' \
  || die "could not extract ops/observability from the tarball"
BUNDLE=$(find "$TMP" -type d -path '*/ops/observability' | head -1)
[ -n "$BUNDLE" ] || die "tarball for $SHA has no ops/observability"
for p in "${REQUIRED[@]}"; do
  [ -e "$BUNDLE/$p" ] || die "bundle at $SHA is missing $p"
done

echo "obs-apply: pre-flight: $OVERLAY must render against $COMPOSE"
compose_ok || die "refused: the overlay does not merge with $COMPOSE (compose error above); nothing was changed"
echo "obs-apply: pre-flight: the secrets the alertmanager will read"
check_heartbeat

BACKUP="$OBS.bak-$(date -u +%Y%m%dT%H%M%SZ)"
trap 'echo "obs-apply: FAILED; previous config kept at $BACKUP (volumes and secrets untouched)" >&2' ERR
mkdir "$BACKUP"
# Config dirs only. secrets/ is deliberately never copied.
for d in "${SERVICES[@]}"; do
  [ ! -d "$OBS/$d" ] || cp -a "$OBS/$d" "$BACKUP/$d"
done
echo "obs-apply: backup -> $BACKUP"

sync_dir() {  # $1 = source dir, $2 = destination (contents replaced)
  mkdir -p "$2"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete "$1/" "$2/"
  else
    find "$2" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    cp -a "$1/." "$2/"
  fi
}

install_bundle() {  # $1 = bundle root; carries no secrets/ and never gets one
  for d in "${SERVICES[@]}"; do sync_dir "$1/$d" "$OBS/$d"; done
}

recreate() {
  ( cd /docker/onesrm && docker compose -f "$COMPOSE" -f "$OVERLAY" \
      up -d --no-deps --force-recreate "${SERVICES[@]}" >/dev/null )
  # --force-recreate is what makes this an activation: the configs are bind
  # mounts read at container start, and Prometheus's reload endpoint is off.
}

prom_get() { docker exec onesrm-prometheus wget -qO- "http://localhost:9090$1" 2>/dev/null || true; }

verify() {
  local i t r g ok=""
  for i in $(seq 1 12); do
    t=$(prom_get /api/v1/targets)
    case "$t" in *'"scrapePool":"onesrm"'*) ;; *) sleep 5; continue ;; esac
    case "$t" in *'"health":"up"'*) ok=1; break ;; esac
    sleep 5
  done
  [ -n "$ok" ] || { echo "  target job onesrm is not up after 60s" >&2; return 1; }
  r=$(prom_get /api/v1/rules)
  for g in "${RULE_GROUPS[@]}"; do
    case "$r" in *"\"name\":\"$g\""*) ;; *) echo "  rule group $g not loaded" >&2; return 1 ;; esac
  done
  docker exec onesrm-grafana test -f /etc/grafana/provisioning/dashboards/onesrm.yml \
    || { echo "  grafana provisioning file missing in the container" >&2; return 1; }
  docker exec onesrm-grafana test -f /etc/grafana/dashboards/onesrm.json \
    || { echo "  grafana dashboard file missing in the container" >&2; return 1; }
  # The runtime user, on the real mount: a secret the process cannot read is
  # the failure this check exists for, and it is silent in every other view.
  docker exec onesrm-alertmanager /bin/sh -c 'test -r /etc/alertmanager/secrets/ntfy_url' \
    || { echo "  the running alertmanager cannot read secrets/ntfy_url" >&2; return 1; }
  if [ -e "$OBS/secrets/watchdog_url" ]; then
    docker exec onesrm-alertmanager /bin/sh -c 'test -r /etc/alertmanager/secrets/watchdog_url' \
      || { echo "  the running alertmanager cannot read secrets/watchdog_url" >&2; return 1; }
  fi
  return 0
}

echo "obs-apply: activating bundle $SHA"
install_bundle "$BUNDLE"
compose_ok || {
  install_bundle "$BACKUP" || die "rollback copy failed; previous config kept at $BACKUP"
  die "refused: the merged config stopped rendering after the copy; previous config restored"
}
recreate
if ! verify; then
  echo "obs-apply: verification failed - rolling back" >&2
  install_bundle "$BACKUP" || die "rollback copy failed; previous config kept at $BACKUP"
  recreate || die "rollback recreate failed; previous config kept at $BACKUP; volumes untouched"
  die "rolled back to the previous bundle; $SHA was NOT activated"
fi

echo "revision: $SHA"
echo "bundle_sha256: $(tar -C "$BUNDLE" -cf - . | sha256sum | cut -d' ' -f1)"
for c in onesrm-prometheus onesrm-alertmanager onesrm-grafana; do
  echo "  $c: $(docker inspect -f '{{.State.Status}}' "$c" 2>/dev/null || echo missing)"
done
echo "backup: $BACKUP"
echo "obs-apply: ok"
