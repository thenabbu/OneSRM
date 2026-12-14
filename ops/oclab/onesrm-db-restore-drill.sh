#!/usr/bin/env bash
# Isolated restore drill for one age-encrypted off-host OneSRM backup.
#
#   onesrm-db-restore-drill.sh /opt/data/backups/srm/srm-<TS>.db.age
#   onesrm-db-restore-drill.sh <artifact> --no-boot        # artifact checks only
#
# Verifies the manifest is complete, both sha256s and sizes match, decrypts with
# the recovery identity into a mode-700 temp dir, checks integrity, schema and
# the users/faculty/helper row counts, then boots the app image with
# --network none and ONE temp bind mount (never /docker/onesrm). A pass is the
# only evidence a backup is restorable; the file existing is not. The app host
# is never contacted.
set -Eeuo pipefail

ART=${1:-}
NO_BOOT=${2:-}
case "$ART" in ""|-h|--help) echo "usage: $0 <artifact.db.age> [--no-boot]" >&2; exit 2 ;; esac

RECOVERY_DIR=${RECOVERY_DIR:-/opt/data/recovery/onesrm}
BACKUP_IDENTITY_FILE=${BACKUP_IDENTITY_FILE:-$RECOVERY_DIR/backup.agekey}
AGE=${AGE_BIN:-age}
IMAGE=${ONESRM_IMAGE:-}
# installed under /usr/local/bin there is no checkout, so the default there is :latest
[ -n "$IMAGE" ] || IMAGE="ghcr.io/thenabbu/onesrm:$(cat "$(dirname "$0")/../../VERSION" 2>/dev/null || echo latest)"
MANIFEST=$ART.manifest.json
STATUS=$ART.drill-status.json
NAME=onesrm-drill-$$
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/onesrm-drill.XXXXXX")
CID=""
OWNER_CHANGED=0
DRILL_ERR=""
STEP=preflight
SNAP_AGE=""

die() { DRILL_ERR=$*; printf 'drill: FAIL %s\n' "$*" >&2; exit 1; }
trap 'DRILL_ERR="step ${STEP} failed (exit $?)"' ERR

write_drill_status() {  # write_drill_status EXIT_CODE — the machine-readable restore result
  [ -e "$ART" ] || return 0
  local err=${DRILL_ERR:-}
  [ -n "$err" ] || err="exit $1"
  python3 - "$STATUS" "$STARTED" "$1" "$err" "$ART" "$SECONDS" "${SNAP_AGE:-}" <<'PY'
import json, os, sys
path, started, rc, err, art, duration, age = sys.argv[1:8]
rc = int(rc)
ok = rc == 0
last = None
try:
    prev = json.load(open(path, encoding="utf-8"))
    last = prev.get("attempt_at") if prev.get("ok") else prev.get("last_success_at")
except Exception:
    pass
if ok:
    last = started
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump({"attempt_at": started, "ok": ok,
               "duration_s": int(duration), "snapshot_age_s": int(age) if age else None,
               "last_success_at": last, "artifact": art,
               "error": err if not ok else None}, f, indent=2, sort_keys=True)
    f.write("\n")
os.replace(tmp, path)
PY
}

cleanup() {
  rc=$?
  trap - ERR   # the cleanup below must not overwrite the recorded cause
  set +e
  write_drill_status "$rc" 2>/dev/null   # a read-only artifact dir must not change the verdict
  [ -n "$CID" ] && docker rm -f "$CID" >/dev/null 2>&1
  if [ "$OWNER_CHANGED" = 1 ]; then
    # the entrypoint chowns /app/data to uid 10001; purge as root from the image
    docker run --rm --entrypoint sh -v "$WORK":/x "$IMAGE" -c 'rm -rf /x/*' >/dev/null 2>&1
  fi
  rm -rf "$WORK" 2>/dev/null
  [ "$rc" -eq 0 ] || printf 'drill: exit %s after %ss\n' "$rc" "$SECONDS" >&2
  exit "$rc"
}
trap cleanup EXIT
umask 077

STEP=preflight
case "$ART" in
  *.db.age) ;;
  *.db|*.db.enc) die "not an age artifact: $ART — legacy .db/.db.enc uses the pre-v3 drill and its own key" ;;
  *) die "not an age artifact: $ART" ;;
esac
[ -r "$ART" ] || die "artifact not readable: $ART"
[ -r "$MANIFEST" ] || die "manifest missing: $MANIFEST (a killed publication never counts)"
[ -r "$BACKUP_IDENTITY_FILE" ] || die "identity not readable: $BACKUP_IDENTITY_FILE"
command -v "$AGE" >/dev/null 2>&1 || die "age binary not found: $AGE"

STEP=manifest
MANIFEST_VALS=$(python3 - "$MANIFEST" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
for k in ("captured_at", "published_at", "complete", "format", "schema_version",
          "plaintext_sha256", "ciphertext_sha256", "plaintext_bytes", "ciphertext_bytes",
          "users", "faculty_rows", "helper_rows", "recipient", "app_revision", "app_image"):
    v = m.get(k, "")
    print(f'{k}={"" if v is None else v}')
PY
)
mfield() { printf '%s\n' "$MANIFEST_VALS" | sed -n "s/^$1=//p"; }

[ "$(mfield complete)" = True ] || die "manifest is not final (complete=$(mfield complete)) — a killed publication cannot be restored"
[ "$(mfield format)" = age-x25519-v1 ] || die "unsupported manifest format: $(mfield format)"
M_SCHEMA=$(mfield schema_version)
case "$M_SCHEMA" in ''|*[!0-9]*) die "manifest has no numeric schema_version" ;; esac
CAPTURED=$(mfield captured_at)
[ -n "$CAPTURED" ] || die "manifest has no captured_at"
SNAP_AGE=$(python3 - "$CAPTURED" <<'PY'
import datetime as dt, sys
t = dt.datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00"))
print(max(0, int((dt.datetime.now(dt.timezone.utc) - t).total_seconds())))
PY
)

STEP=integrity
CIPHER_SHA=$(sha256sum "$ART" | cut -d' ' -f1)
[ "$CIPHER_SHA" = "$(mfield ciphertext_sha256)" ] \
  || die "artifact sha256 != manifest — truncated or tampered"
[ "$(stat -c %s "$ART")" = "$(mfield ciphertext_bytes)" ] \
  || die "artifact size != manifest ciphertext_bytes — truncated"
echo "drill: artifact sha256 ok ($CIPHER_SHA)"

STEP=decrypt
if ! "$AGE" -d -i "$BACKUP_IDENTITY_FILE" -o "$WORK/srm.db" "$ART" 2>"$WORK/age.err"; then
  die "artifact does not authenticate with $BACKUP_IDENTITY_FILE — wrong identity or tampered artifact ($(head -n 1 "$WORK/age.err" 2>/dev/null))"
fi
[ "$(sha256sum "$WORK/srm.db" | cut -d' ' -f1)" = "$(mfield plaintext_sha256)" ] \
  || die "decrypted sha256 != manifest — wrong identity or corrupt artifact"
[ "$(stat -c %s "$WORK/srm.db")" = "$(mfield plaintext_bytes)" ] \
  || die "decrypted size != manifest plaintext_bytes"
echo "drill: decrypted sha256 ok"

STEP=data
read -r INTEGRITY USERS SCHEMA TABLES FACULTY HELPERS <<<"$(python3 - "$WORK/srm.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
names = sorted(r[0] for r in c.execute("select name from sqlite_master where type='table'"))
def rows(table):
    try:
        return c.execute("select count(*) from " + table).fetchone()[0]
    except sqlite3.Error:
        return -1
print(c.execute("pragma integrity_check").fetchone()[0],
      c.execute("select count(*) from users").fetchone()[0],
      c.execute("select coalesce(max(version),0) from schema_version").fetchone()[0],
      ",".join(names), rows("faculty"), rows("helper_cache"))
PY
)"
[ "$INTEGRITY" = ok ] || die "pragma integrity_check: $INTEGRITY"
[ "$USERS" -gt 0 ] || die "restored DB has 0 users"
[ "$SCHEMA" = "$M_SCHEMA" ] || die "restored schema $SCHEMA != manifest schema $M_SCHEMA"
M_USERS=$(mfield users)
if [ -n "$M_USERS" ] && [ "$M_USERS" != "" ] && [ "$USERS" != "$M_USERS" ]; then
  die "restored users $USERS != manifest users $M_USERS"
fi
M_FAC=$(mfield faculty_rows)
if [ -n "$M_FAC" ] && [ "$FACULTY" != "$M_FAC" ]; then
  die "restored faculty rows $FACULTY != manifest $M_FAC"
fi
M_HELP=$(mfield helper_rows)
if [ -n "$M_HELP" ] && [ "$HELPERS" != "$M_HELP" ]; then
  die "restored helper rows $HELPERS != manifest $M_HELP"
fi
echo "drill: integrity ok, $USERS users, schema $SCHEMA, faculty $FACULTY, helper $HELPERS"

has() {
  case ",$TABLES," in
    *",$1,"*) printf '  ok  table %s\n' "$1" ;;
    *) die "manifest schema $M_SCHEMA requires table $1, absent from the artifact" ;;
  esac
}
if [ "$M_SCHEMA" -ge 21 ]; then has helper_cache; fi
if [ "$M_SCHEMA" -ge 22 ]; then
  has faculty; has faculty_field_history; has faculty_rooms; has faculty_taught
fi

if [ "$NO_BOOT" = --no-boot ]; then
  echo "drill: --no-boot — container arm skipped"
else
  STEP=boot
  echo "drill: boot $IMAGE (--network none, temp data dir only) as $NAME"
  CID=$(docker run -d --rm --network none --name "$NAME" -v "$WORK":/app/data "$IMAGE") \
    || die "docker run failed for $IMAGE"
  OWNER_CHANGED=1
  OK=0
  for _ in $(seq 1 45); do
    if docker exec "$CID" python3 -c \
        'import urllib.request as u; raise SystemExit(0 if u.urlopen("http://127.0.0.1:8080/healthz", timeout=2).status == 200 else 1)' \
        >/dev/null 2>&1; then OK=1; break; fi
    sleep 2
  done
  if [ "$OK" != 1 ]; then
    docker logs --tail 25 "$CID" >&2 || true
    die "/healthz never answered 200 inside the throwaway container"
  fi
  echo "drill: /healthz ok inside the throwaway container"
fi

printf 'DRILL PASS — schema %s, %s users, faculty %s, helper %s, RTO %ss, snapshot age %sh%02dm (%s, rev %s)\n' \
  "$SCHEMA" "$USERS" "$FACULTY" "$HELPERS" "$SECONDS" "$((SNAP_AGE / 3600))" "$((SNAP_AGE % 3600 / 60))" \
  "$CAPTURED" "$(mfield app_revision)"
