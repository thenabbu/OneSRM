#!/usr/bin/env bash
# onesrm-obs-apply - activate a versioned observability config bundle.
#
# CONFIG ONLY: it never recreates onesrm/onesrm-dev, never deletes a volume,
# and never copies or prints /docker/onesrm/obs/secrets/. The one secret it
# reads is the Grafana admin password, inside its own container, to
# authenticate the read-only provisioning probe; it is never echoed or stored.
#
# Installed on oclab as /usr/local/bin/onesrm-obs-apply.sh from this repo copy
# (install line in ops/oclab/README.md). The locked deploy surface runs it as:
#   SSH_ORIGINAL_COMMAND="obs-apply <sha>" /usr/local/bin/onesrm-deploy
#
# One run: take the lock -> fetch the bundle -> validate it and the rendered
# compose with the deployed pinned binaries -> keep a VERIFIED copy of the live
# config -> copy -> recreate ONLY prometheus/alertmanager/grafana -> probe the
# live APIs and the loaded bytes. Any failure from the copy onward goes through
# ONE recovery path: restore, recreate, re-verify, exit nonzero. It reports
# whether the rollback itself worked, and always names the retained path.
set -euo pipefail

REPO=thenabbu/OneSRM
# Test seam: tests/unit/test_obs_apply_rollback.py points this at a throwaway
# tree. The live deployment keeps the default.
ROOT=${ONESRM_OBS_ROOT:-/docker/onesrm}
COMPOSE=$ROOT/docker-compose.yml
OVERLAY=$ROOT/docker-compose.obs.yml
OBS=$ROOT/obs
LOCK=$ROOT/.obs-apply.lock
SERVICES=(prometheus alertmanager grafana)
# Files/dirs a bundle must carry. tests/unit/test_observability_assets.py reads
# this list and checks every path exists in the repo tree.
REQUIRED=(prometheus/prometheus.yml prometheus/rules/onesrm.yml alertmanager/alertmanager.yml grafana/provisioning grafana/dashboards/onesrm.json)
# The validators are the exact digest-pinned images the overlay deploys.
# t_apply_validator_pins keeps these equal to ops/oclab/obs/.
PROM_IMG='prom/prometheus:v3.13.4@sha256:87861b8cf91579109319ebc300f3f1060e6da9c05d6ae8ad15a20c879e84e32e'
AM_IMG='prom/alertmanager:v0.34.1@sha256:e9733bafb1bdef9b00e25a21f8f99dc26a22224bf16641ad754d1649f4c3357a'
# service|bundle file|path inside that container — the bytes the service reads.
IDENT='prometheus|prometheus/prometheus.yml|/etc/prometheus/prometheus.yml
prometheus|prometheus/rules/onesrm.yml|/etc/prometheus/rules/onesrm.yml
alertmanager|alertmanager/alertmanager.yml|/etc/alertmanager/alertmanager.yml
grafana|grafana/dashboards/onesrm.json|/etc/grafana/dashboards/onesrm.json
grafana|grafana/provisioning/dashboards/onesrm.yml|/etc/grafana/provisioning/dashboards/onesrm.yml
grafana|grafana/provisioning/datasources/prometheus.yml|/etc/grafana/provisioning/datasources/prometheus.yml'
GRAFANA=http://127.0.0.1:3100
# Probe retries cover a slow container start; the fixture suite shortens them.
TRIES=${OBS_APPLY_PROBE_TRIES:-12}
PAUSE=${OBS_APPLY_PROBE_PAUSE:-5}

die() { echo "obs-apply: $*" >&2; exit 1; }
refuse() { echo "obs-apply: $*" >&2; exit 2; }  # usage errors, same code as onesrm-deploy
# A merged render is the only proof the fragment fits the box compose: compose
# APPENDS sequence fields, and a duplicated item fails validation at `up` time.
compose_ok() { docker compose -f "$COMPOSE" -f "$OVERLAY" config -q >/dev/null; }

# The two heartbeat modes, and the only place a bad secret can surface before it
# costs a page. Alertmanager v0.34.1 does NOT resolve url_file at load: it boots
# with the file missing, empty or holding `not-a-url` (checked against the
# pinned image), and the mistake then shows up only as one failed delivery per
# beat in the container log. Read-only: safe on a fresh bring-up and before
# every apply.
check_secret() {  # $1 = file name; 0 = present and usable, 1 = absent
  local f="$OBS/secrets/$1"
  [ -e "$f" ] || return 1
  [ -f "$f" ] || die "secrets/$1 is not a regular file (docker creates a directory when a bind source is missing) — remove it and write the URL"
  [ -s "$f" ] || die "secrets/$1 is empty, so that delivery goes nowhere"
  grep -Eq '^https?://[^[:space:]]+$' "$f" \
    || die "secrets/$1 is not one http(s) URL (one line, no quotes, no whitespace)"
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
command -v flock >/dev/null || die "flock (util-linux) is required to serialize applies"
command -v python3 >/dev/null || die "python3 is required to parse the live APIs"

# 1. Serialize: a second apply must never interleave a copy or a recreate with
# this one. It refuses rather than queueing behind a failed activation.
exec 9>"$LOCK" || die "cannot create $LOCK"
flock -n 9 || refuse "another obs-apply holds $LOCK; wait for it to finish, then re-run"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# Structural Prometheus probes. Two independent greps let a healthy target in
# one pool vouch for a dead one in another; these read one object per question.
cat > "$TMP/probe.py" <<'PY'
import json
import sys


def load():
    try:
        return json.load(sys.stdin)["data"]
    except Exception as e:  # a 401 body or a booting service: one line, no traceback
        sys.exit(f"unreadable Prometheus API response: {e}")


def targets(job):
    found = [t for t in load().get("activeTargets") or [] if t.get("scrapePool") == job]
    if len(found) != 1:
        sys.exit(f"expected exactly one target in scrape pool {job!r}, found {len(found)}")
    t = found[0]
    if t.get("health") != "up":
        sys.exit(f"target {job}/{t.get('labels', {}).get('instance')} is "
                 f"{t.get('health')!r}: {t.get('lastError') or 'no error reported'}")


def rules(*groups):
    loaded = {g.get("name"): g for g in load().get("groups") or []}
    missing = [g for g in groups if g not in loaded]
    if missing:
        sys.exit(f"rule groups not loaded: {missing}")
    bad = [(g, r.get("name"), r.get("health"))
           for g in groups for r in loaded[g].get("rules") or [] if r.get("health") != "ok"]
    if bad:
        sys.exit(f"rules not healthy: {bad[:3]}")


def grafana_health():
    d = _json()
    if d.get("database") != "ok":
        sys.exit(f"/api/health reports database={d.get('database')!r}")


def grafana_datasource(uid):
    d = _json()
    if d.get("uid") != uid:
        sys.exit(f"datasource uid is {d.get('uid')!r}, expected {uid!r}")
    if d.get("type") != "prometheus":
        sys.exit(f"datasource {uid!r} has type {d.get('type')!r}, expected 'prometheus'")


def grafana_dashboard(uid):
    d = _json()
    got = (d.get("dashboard") or {}).get("uid")
    if got != uid:
        sys.exit(f"dashboard uid is {got!r}, expected {uid!r}")


def _json():
    try:
        return json.load(sys.stdin)
    except Exception as e:
        sys.exit(f"unreadable Grafana API response: {e}")


{"targets": targets, "rules": rules, "grafana-health": grafana_health,
 "grafana-datasource": grafana_datasource,
 "grafana-dashboard": grafana_dashboard}[sys.argv[1]](*sys.argv[2:])
PY

# 2. Fetch and validate the candidate BEFORE any live file is touched.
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

echo "obs-apply: validating the candidate bundle"
# The tree is piped in over stdin: the image declares VOLUME /etc/prometheus,
# which shadows a bind mount, and this keeps the check location-independent.
tar -C "$BUNDLE/prometheus" -cf - . | docker run --rm -i --entrypoint sh "$PROM_IMG" -c '
  set -e
  mkdir -p /tmp/w && tar -xf - -C /tmp/w
  sed -i "s#/etc/prometheus#/tmp/w#g" /tmp/w/prometheus.yml
  promtool check config /tmp/w/prometheus.yml
  promtool check rules /tmp/w/rules/onesrm.yml' >/dev/null \
  || die "candidate $SHA fails promtool (pinned image); nothing was changed"
tar -C "$BUNDLE/alertmanager" -cf - . | docker run --rm -i --entrypoint sh "$AM_IMG" -c '
  set -e
  mkdir -p /tmp/w && tar -xf - -C /tmp/w
  amtool check-config /tmp/w/alertmanager.yml' >/dev/null \
  || die "candidate $SHA fails amtool check-config (pinned image); nothing was changed"
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$BUNDLE/grafana/dashboards/onesrm.json" \
  || die "candidate $SHA has an unparseable dashboard JSON; nothing was changed"

echo "obs-apply: pre-flight: $OVERLAY must render against $COMPOSE"
compose_ok || die "refused: the overlay does not merge with $COMPOSE (compose error above); nothing was changed"
echo "obs-apply: pre-flight: the secrets alertmanager will read"
check_heartbeat

# 3. Keep a VERIFIED copy of the live config before replacing anything.
BACKUP="$OBS.bak-$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir "$BACKUP" || die "cannot create $BACKUP; nothing was changed"
for d in "${SERVICES[@]}"; do
  [ -d "$OBS/$d" ] || continue
  cp -a "$OBS/$d" "$BACKUP/$d"
  diff -r "$OBS/$d" "$BACKUP/$d" >/dev/null \
    || die "backup of $d does not match $OBS/$d ($BACKUP is incomplete); nothing was changed"
done
echo "obs-apply: backup -> $BACKUP (verified)"

sync_dir() {  # $1 = source dir, $2 = destination (contents replaced)
  mkdir -p "$2" || return 1
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete "$1/" "$2/"
  else
    find "$2" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    cp -a "$1/." "$2/"
  fi
}

install_bundle() {  # $1 = bundle root; carries no secrets/ and never gets one
  local d
  for d in "${SERVICES[@]}"; do
    sync_dir "$1/$d" "$OBS/$d" || return 1
  done
}

recreate() {
  ( cd "$ROOT" && docker compose -f "$COMPOSE" -f "$OVERLAY" \
      up -d --no-deps --force-recreate "${SERVICES[@]}" >/dev/null )
  # --force-recreate is what makes this an activation: the configs are bind
  # mounts read at container start, and Prometheus's reload endpoint is off.
}

prom_get() { docker exec onesrm-prometheus wget -qO- "http://localhost:9090$1" 2>/dev/null || true; }

# The admin password never reaches argv: curl reads it from a config line on stdin.
grafana_get() {  # $1 = API path
  printf 'user = "admin:%s"\n' "$(printf '%s' "$GRAFANA_PW" | sed 's/[\\"]/\\&/g')" \
    | curl -fsS --config - "$GRAFANA$1" 2>/dev/null
}

grafana_provisioned() {  # $1 = datasource uid, $2 = dashboard uid
  local body hint="a 401 means the secret-file admin password is stale"
  body=$(grafana_get /api/health) || { gerr="/api/health did not answer"; return 1; }
  printf '%s' "$body" | python3 "$TMP/probe.py" grafana-health 2>"$TMP/probe.err" \
    || { gerr=$(cat "$TMP/probe.err"); return 1; }
  body=$(grafana_get "/api/datasources/uid/$1") \
    || { gerr="GET /api/datasources/uid/$1 failed, datasource not provisioned ($hint)"; return 1; }
  printf '%s' "$body" | python3 "$TMP/probe.py" grafana-datasource "$1" 2>"$TMP/probe.err" \
    || { gerr=$(cat "$TMP/probe.err"); return 1; }
  body=$(grafana_get "/api/dashboards/uid/$2") \
    || { gerr="GET /api/dashboards/uid/$2 failed, dashboard not provisioned ($hint)"; return 1; }
  printf '%s' "$body" | python3 "$TMP/probe.py" grafana-dashboard "$2" 2>"$TMP/probe.err" \
    || { gerr=$(cat "$TMP/probe.err"); return 1; }
}

tree_sha() {  # content+name hash of one dir, order-stable
  ( cd "$1" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum ) \
    | sha256sum | cut -d' ' -f1
}

content_sha() {  # $1 = bundle root; secrets/ is not a service dir and is never read
  local d
  for d in "${SERVICES[@]}"; do tree_sha "$1/$d"; done | sha256sum | cut -d' ' -f1
}

verify_loaded() {  # $1 = bundle dir whose bytes must now be the live ones
  local dir=$1 d svc rel path want got
  local job ds dash
  local -a groups=()
  local gerr="" ok=""

  job=$(sed -n 's/^ *- *job_name: *//p' "$dir/prometheus/prometheus.yml" | head -1)
  ds=$(sed -n 's/^ *uid: *//p' "$dir/grafana/provisioning/datasources/prometheus.yml" | head -1)
  dash=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["uid"])' \
    "$dir/grafana/dashboards/onesrm.json")
  mapfile -t groups < <(sed -n 's/^  - name: *//p' "$dir/prometheus/rules/onesrm.yml")
  if [ -z "$job" ] || [ -z "$ds" ] || [ -z "$dash" ] || [ "${#groups[@]}" -eq 0 ]; then
    echo "  $dir does not declare a job, datasource uid, dashboard uid and rule groups" >&2
    return 1
  fi

  # a) the app target itself must be the healthy one: one object, not two greps
  for _ in $(seq 1 "$TRIES"); do
    if prom_get /api/v1/targets | python3 "$TMP/probe.py" targets "$job" 2>"$TMP/probe.err"; then
      ok=1
      break
    fi
    sleep "$PAUSE"
  done
  [ -n "$ok" ] || {
    cat "$TMP/probe.err" >&2
    echo "  scrape pool '$job' was not healthy after $((TRIES * PAUSE))s" >&2
    return 1
  }

  # b) every rule group the candidate declares is loaded, every rule healthy
  ok=""
  for _ in $(seq 1 "$TRIES"); do
    if prom_get /api/v1/rules | python3 "$TMP/probe.py" rules "${groups[@]}" 2>"$TMP/probe.err"; then
      ok=1
      break
    fi
    sleep "$PAUSE"
  done
  [ -n "$ok" ] || {
    cat "$TMP/probe.err" >&2
    echo "  expected rules were not loaded and healthy after $((TRIES * PAUSE))s" >&2
    return 1
  }

  # c) Grafana provisioned the datasource and dashboard, not merely mounted them
  GRAFANA_PW=$(docker exec -u 472:472 onesrm-grafana cat /run/secrets/grafana_admin 2>/dev/null || true)
  if [ -z "$GRAFANA_PW" ]; then
    echo "  cannot read the Grafana admin secret inside onesrm-grafana" >&2
    return 1
  fi
  ok=""
  for _ in $(seq 1 "$TRIES"); do
    if grafana_provisioned "$ds" "$dash"; then
      ok=1
      break
    fi
    sleep "$PAUSE"
  done
  GRAFANA_PW=""
  [ -n "$ok" ] || { echo "  Grafana provisioning failed: $gerr" >&2; return 1; }

  # d) the bytes each container READS are the candidate's bytes
  while IFS='|' read -r svc rel path; do
    [ -n "$svc" ] || continue
    want=$(sha256sum "$dir/$rel" | cut -d' ' -f1)
    got=$(docker exec "onesrm-$svc" cat "$path" 2>/dev/null | sha256sum | cut -d' ' -f1)
    [ "$want" = "$got" ] || { echo "  loaded $path differs from $dir/$rel" >&2; return 1; }
  done <<< "$IDENT"

  # e) the installed tree is exactly the bundle, no stale file left behind
  for d in "${SERVICES[@]}"; do
    [ "$(tree_sha "$OBS/$d")" = "$(tree_sha "$dir/$d")" ] \
      || { echo "  installed $OBS/$d differs from $dir/$d" >&2; return 1; }
  done

  # f) the secrets the alertmanager reads as its OWN user (uid 65534), not root
  local f
  for f in ntfy_url watchdog_url; do
    [ -e "$OBS/secrets/$f" ] || continue
    docker exec onesrm-alertmanager /bin/sh -c "test -r /etc/alertmanager/secrets/$f" \
      || { echo "  the running alertmanager cannot read secrets/$f" >&2; return 1; }
  done
}

recover() {  # $1 = the step that failed; ONE path for copy, recreate and verify
  local step=$1
  local hint="cd $ROOT && docker compose -f $COMPOSE -f $OVERLAY up -d --no-deps --force-recreate ${SERVICES[*]}"
  echo "obs-apply: activation failed at '$step'; restoring the retained bundle" >&2
  if ! install_bundle "$BACKUP"; then
    die "ROLLBACK COPY FAILED after '$step'. Retained rollback path: $BACKUP (the live tree may be partial). Restore it by hand into $OBS, then run: $hint (runbook: Config-only apply and rollback)."
  fi
  if ! recreate; then
    die "ROLLBACK RECREATE FAILED after '$step'. Retained rollback path: $BACKUP. The previous config is on disk but NOT loaded. Fix docker, then run: $hint. Do not re-run obs-apply blind."
  fi
  if ! verify_loaded "$BACKUP"; then
    die "ROLLBACK VERIFICATION FAILED after '$step'. Retained rollback path: $BACKUP. STOP: the previous config is on disk but the stack is not proven healthy; inspect the checks above."
  fi
  die "'$step' failed; previous config was restored, recreated and verified; $SHA was NOT activated; rollback copy kept at $BACKUP"
}

echo "obs-apply: activating bundle $SHA"
if ! install_bundle "$BUNDLE"; then recover copy; fi
if ! compose_ok; then recover "merged config render after copy"; fi
if ! recreate; then recover recreate; fi
if ! verify_loaded "$BUNDLE"; then recover verify; fi

echo "revision: $SHA"
echo "active_sha256: $(content_sha "$OBS")"
echo "bundle_sha256: $(content_sha "$BUNDLE")"
for c in onesrm-prometheus onesrm-alertmanager onesrm-grafana; do
  echo "  $c: $(docker inspect -f '{{.State.Status}}' "$c" 2>/dev/null || echo missing)"
done
echo "backup: $BACKUP"
echo "obs-apply: ok"
