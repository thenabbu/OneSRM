#!/usr/bin/env bash
# Isolated restore drill for one encrypted off-host OneSRM backup.
#
#   onesrm-db-restore-drill.sh /opt/data/backups/srm/srm-<TS>.db.enc
#   onesrm-db-restore-drill.sh <artifact> --no-boot        # artifact checks only
#
# Verifies both sha256s against the manifest (tamper/truncation), decrypts into a
# mode-700 temp dir, then proves the DB and boots the app image against it with
# --network none and ONE bind mount (the temp dir, never /docker/onesrm). A pass
# is the only evidence a backup is restorable; the file existing is not.
set -Eeuo pipefail

ART=${1:-}
NO_BOOT=${2:-}
case "$ART" in ""|-h|--help) echo "usage: $0 <artifact.db.enc> [--no-boot]" >&2; exit 2 ;; esac

BACKUP_KEY_FILE=${BACKUP_KEY_FILE:-/opt/data/keys/onesrm-backup.key}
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

die() { DRILL_ERR=$*; printf 'drill: FAIL %s\n' "$*" >&2; exit 1; }
trap 'DRILL_ERR="line $LINENO: ${BASH_COMMAND:0:160}"' ERR

write_drill_status() {  # write_drill_status EXIT_CODE — the machine-readable restore result
  [ -e "$ART" ] || return 0
  local err=${DRILL_ERR:-}
  [ -n "$err" ] || err="exit $1"
  python3 - "$STATUS" "$STARTED" "$1" "$err" <<'PY'
import json, os, sys
path, started, rc, err = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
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
    json.dump({"attempt_at": started, "ok": ok, "last_success_at": last,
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

[ -r "$ART" ] || die "artifact not readable: $ART"
[ -r "$MANIFEST" ] || die "manifest missing: $MANIFEST (the backup writes one beside every artifact)"
[ -r "$BACKUP_KEY_FILE" ] || die "key not readable: $BACKUP_KEY_FILE"

MANIFEST_VALS=$(python3 - "$MANIFEST" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
for k in ("captured_at", "schema_version", "plaintext_sha256", "ciphertext_sha256",
          "plaintext_bytes", "app_revision", "iter"):
    print(f'{k}={m.get(k, "")}')
PY
)
mfield() { printf '%s\n' "$MANIFEST_VALS" | sed -n "s/^$1=//p"; }

M_SCHEMA=$(mfield schema_version)
case "$M_SCHEMA" in ''|*[!0-9]*) die "manifest has no numeric schema_version" ;; esac
ITER=$(mfield iter)   # the backup records the count it used; never assume it
case "$ITER" in ''|*[!0-9]*) ITER=200000 ;; esac
CIPHER_SHA=$(sha256sum "$ART" | cut -d' ' -f1)
[ "$CIPHER_SHA" = "$(mfield ciphertext_sha256)" ] \
  || die "artifact sha256 != manifest — truncated or tampered"
echo "drill: artifact sha256 ok ($CIPHER_SHA)"

echo "drill: decrypt -> $WORK/srm.db"
openssl enc -d -aes-256-cbc -pbkdf2 -iter "$ITER" -salt \
  -pass file:"$BACKUP_KEY_FILE" -in "$ART" -out "$WORK/srm.db"
[ "$(sha256sum "$WORK/srm.db" | cut -d' ' -f1)" = "$(mfield plaintext_sha256)" ] \
  || die "decrypted sha256 != manifest — wrong key or corrupt artifact"
[ "$(stat -c %s "$WORK/srm.db")" = "$(mfield plaintext_bytes)" ] \
  || die "decrypted size != manifest plaintext_bytes"
echo "drill: decrypted sha256 ok"

read -r INTEGRITY USERS SCHEMA TABLES <<<"$(python3 - "$WORK/srm.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
names = sorted(r[0] for r in c.execute("select name from sqlite_master where type='table'"))
print(c.execute("pragma integrity_check").fetchone()[0],
      c.execute("select count(*) from users").fetchone()[0],
      c.execute("select coalesce(max(version),0) from schema_version").fetchone()[0],
      ",".join(names))
PY
)"
[ "$INTEGRITY" = ok ] || die "pragma integrity_check: $INTEGRITY"
[ "$USERS" -gt 0 ] || die "restored DB has 0 users"
[ "$SCHEMA" = "$M_SCHEMA" ] || die "restored schema $SCHEMA != manifest schema $M_SCHEMA"
echo "drill: integrity ok, $USERS users, schema $SCHEMA"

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

AGE=$(python3 - "$(mfield captured_at)" <<'PY'
import datetime as dt, sys
t = dt.datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00"))
print(int((dt.datetime.now(dt.timezone.utc) - t).total_seconds()))
PY
)

if [ "$NO_BOOT" = --no-boot ]; then
  echo "drill: --no-boot — container arm skipped"
else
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

printf 'DRILL PASS — schema %s, %s users, RTO %ss, snapshot age %sh%02dm (%s, rev %s)\n' \
  "$SCHEMA" "$USERS" "$SECONDS" "$((AGE / 3600))" "$((AGE % 3600 / 60))" \
  "$(mfield captured_at)" "$(mfield app_revision)"
