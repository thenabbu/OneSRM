#!/usr/bin/env bash
# Canonical v2 of the off-host OneSRM DB backup. Runs on the LAB host (the box
# that owns the destination) and pulls from the oclab VPS over ssh.
# Rollback: the pre-v2 script stays at /opt/data/scripts/onesrm-db-backup.sh.
#
#   onesrm-db-backup.sh              snapshot oracle:onesrm, encrypt, verify, publish
#   onesrm-db-backup.sh --selftest   same crypto/manifest path on a local fixture
#                                    (no ssh, no docker); prints the manifest, exit 0/1
#
# A published file is not a success. Success = this script exited 0 AND
# status.json says ok AND the weekly onesrm-db-restore-drill.sh booted it.
set -Eeuo pipefail

BACKUP_DEST=${BACKUP_DEST:-/opt/data/backups/srm}
BACKUP_KEY_FILE=${BACKUP_KEY_FILE:-/opt/data/keys/onesrm-backup.key}
RETENTION_DAYS=${RETENTION_DAYS:-14}
ONESRM_CONTAINER=${ONESRM_CONTAINER:-onesrm}
ONESRM_REMOTE=${ONESRM_REMOTE:-oracle}
OPENSSL_ITER=200000            # the restore drill reads the count from the manifest
SSH="ssh -o BatchMode=yes -o ConnectTimeout=10"   # a stalled link must not hang the daily job
CONTAINER_DB=/app/data/srm.db
CONTAINER_SNAP=/tmp/onesrm-snapshot.db

MODE=${1:-}
case "$MODE" in --selftest|"") ;; *) echo "usage: $0 [--selftest]" >&2; exit 2 ;; esac

TS=$(TZ=Asia/Kolkata date +%Y%m%d-%H%M%S)
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
SECONDS=0
ERRMSG=""
KEY_ID=""
ART=""
CIPHER_SHA=""
CIPHER_BYTES=0
WORK=$(mktemp -d "${TMPDIR:-/tmp}/onesrm-backup.XXXXXX")
SELFTEST_DB=""

if [ "$MODE" = --selftest ]; then
  # a selftest must never touch the production destination or key
  BACKUP_DEST=${SELFTEST_DEST:-$WORK/dest}
  BACKUP_KEY_FILE=${SELFTEST_KEY:-$WORK/key}
fi
STATUS_FILE=${STATUS_FILE:-$BACKUP_DEST/status.json}

die() { ERRMSG=$*; printf 'backup: %s\n' "$*" >&2; exit 1; }
# the exit trap below always publishes status.json, so a failed run is visible
trap 'ERRMSG="line $LINENO: ${BASH_COMMAND:0:160} failed"' ERR
trap finish EXIT

write_json() {  # write_json FILE key=value...  — atomic, numbers/bools coerced
  python3 - "$@" <<'PY'
import json, os, sys
out, pairs = sys.argv[1], sys.argv[2:]
d = {}
for a in pairs:
    k, v = a.split("=", 1)
    if v == "":
        d[k] = None
    elif v in ("true", "false"):
        d[k] = v == "true"
    elif v.isdigit():
        d[k] = int(v)
    else:
        d[k] = v
tmp = out + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(d, f, indent=2, sort_keys=True)
    f.write("\n")
os.replace(tmp, out)
PY
}

finish() {
  rc=$?
  trap - ERR   # the cleanup ssh below fails whenever the VPS is unreachable; it must not overwrite the real cause
  set +e
  if [ "$rc" -ne 0 ] && [ -z "$ERRMSG" ]; then ERRMSG="exit $rc"; fi  # set -u exits bypass the ERR trap
  if [ -n "$ART" ]; then rm -f "$ART.part"; fi   # a failed run must not leave a .part beside the artifacts
  if [ "$MODE" != --selftest ]; then
    # never leave a plaintext snapshot behind on the VPS, whatever happened
    $SSH "$ONESRM_REMOTE" "docker exec $ONESRM_CONTAINER rm -f $CONTAINER_SNAP" >/dev/null 2>&1
  fi
  # a failed run overwrites status.json, so the last success survives only in the newest manifest
  LAST_SUCCESS=""
  newest_mf=$(ls -1t "$BACKUP_DEST"/srm-*.db.enc.manifest.json 2>/dev/null | head -1) || true
  if [ -n "$newest_mf" ]; then
    LAST_SUCCESS=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("captured_at",""))' "$newest_mf" 2>/dev/null) || true
  fi
  mkdir -p "$(dirname "$STATUS_FILE")"
  write_json "$STATUS_FILE" attempt_at="$STARTED" \
    ok="$([ "$rc" -eq 0 ] && echo true || echo false)" \
    artifact="$ART" sha256="$CIPHER_SHA" bytes="$CIPHER_BYTES" \
    duration_s="$SECONDS" error="$ERRMSG" key_id="$KEY_ID" last_success_at="$LAST_SUCCESS"
  rm -rf "$WORK"   # last: a default --selftest destination lives inside it
  exit "$rc"
}

guard_key() {
  if [ "$MODE" = --selftest ] && [ ! -f "$BACKUP_KEY_FILE" ]; then
    mkdir -p "$(dirname "$BACKUP_KEY_FILE")"
    openssl rand -hex 32 > "$BACKUP_KEY_FILE"
    chmod 600 "$BACKUP_KEY_FILE"
    echo "backup: selftest generated a throwaway key at $BACKUP_KEY_FILE"
  fi
  [ -r "$BACKUP_KEY_FILE" ] || die "key file $BACKUP_KEY_FILE missing — openssl rand -hex 32 > $BACKUP_KEY_FILE; chmod 600"
  mode=$(stat -c %a "$BACKUP_KEY_FILE")
  case "$mode" in 600|400) ;; *) die "key file $BACKUP_KEY_FILE is mode $mode — chmod 600" ;; esac
  case "$BACKUP_KEY_FILE" in "$BACKUP_DEST"/*) die "key file must not live inside BACKUP_DEST ($BACKUP_DEST)" ;; esac
  # aes-256-cbc accepts any passphrase, so a garbage key only fails at restore time
  tr -d '\n' < "$BACKUP_KEY_FILE" | grep -qE '^[0-9a-f]{64}$' \
    || die "key file $BACKUP_KEY_FILE is not exactly 64 hex characters — regenerate: openssl rand -hex 32 > $BACKUP_KEY_FILE; chmod 600"
  KEY_ID=$(sha256sum "$BACKUP_KEY_FILE" | cut -d' ' -f1)
  # a replaced key cannot decrypt the existing artifacts, so rotation is deliberate
  prev_mf=$(ls -1t "$BACKUP_DEST"/srm-*.db.enc.manifest.json 2>/dev/null | head -1) || true
  if [ -n "$prev_mf" ]; then
    prev_id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("key_id",""))' "$prev_mf" 2>/dev/null) || true
    if [ -n "$prev_id" ] && [ "$prev_id" != "$KEY_ID" ] && [ "${ALLOW_KEY_ROTATION:-0}" != 1 ]; then
      die "key_id changed $prev_id -> $KEY_ID — re-verify the new key against the off-host copy, then re-run with ALLOW_KEY_ROTATION=1"
    fi
  fi
  OPENSSL_V=$(openssl version | cut -d' ' -f1-2)
}

# Snapshot through the SQLite online-backup API and report what it measured.
# Prints one JSON line. Works in the container (default paths) and locally
# (two args: live db, snapshot path) so --selftest exercises the same code.
META_PY='
import json, os, sqlite3, sys
live = sys.argv[1] if len(sys.argv) > 1 else "/app/data/srm.db"
snap = sys.argv[2] if len(sys.argv) > 2 else "/tmp/onesrm-snapshot.db"
s = sqlite3.connect(live)
d = sqlite3.connect(snap)
s.backup(d)
d.close()
s.close()
c = sqlite3.connect(snap)
print(json.dumps({
    "integrity": c.execute("pragma integrity_check").fetchone()[0],
    "users": c.execute("select count(*) from users").fetchone()[0],
    "schema_version": c.execute("select coalesce(max(version),0) from schema_version").fetchone()[0],
    "bytes": os.path.getsize(snap),
    "sqlite": sqlite3.sqlite_version,
}))
'

snapshot_stream() {
  if [ "$MODE" = --selftest ]; then
    cat "$WORK/snap.db"
  else
    $SSH "$ONESRM_REMOTE" "docker exec $ONESRM_CONTAINER cat $CONTAINER_SNAP"
  fi
}

retain() {
  newest=$(ls -1t "$BACKUP_DEST"/srm-*.db.enc 2>/dev/null | head -1) || true
  [ -n "$newest" ] || return 0
  find "$BACKUP_DEST" -maxdepth 1 -name 'srm-*.db.enc' -mtime "+$RETENTION_DAYS" -print0 \
    | while IFS= read -r -d '' f; do
        [ "$f" = "$newest" ] && continue   # the newest artifact is never pruned
        echo "backup: prune $f"
        rm -f "$f" "$f.manifest.json" "$f.drill-status.json"
      done
}

mkdir -p "$BACKUP_DEST"
guard_key

if [ "$MODE" = --selftest ]; then
  SELFTEST_DB=$WORK/fixture.db
  python3 - "$SELFTEST_DB" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.executescript("""
create table schema_version (version integer primary key, description text, duration_ms integer);
create table users (id integer primary key, netid text not null unique);
create table helper_cache (key text primary key, payload text, fetched_at real);
create table faculty (id integer primary key, name_norm text, department_code text);
create table faculty_field_history (id integer primary key, faculty_id integer, field text, value text, observed_at real);
create table faculty_rooms (id integer primary key, faculty_id integer, room text, block text, netid text);
create table faculty_taught (id integer primary key, faculty_id integer, subject text);
""")
c.execute("insert into schema_version(version, description) values (22, 'selftest fixture')")
c.execute("insert into users(netid) values ('fixture0001')")
c.commit()
c.close()
PY
  echo "backup: selftest fixture $SELFTEST_DB"
fi

if [ "$MODE" = --selftest ]; then
  META=$(python3 -c "$META_PY" "$SELFTEST_DB" "$WORK/snap.db")
  SRC="selftest:fixture"
  APP_IMAGE=selftest
  APP_REV=selftest
else
  META=$($SSH "$ONESRM_REMOTE" "docker exec $ONESRM_CONTAINER python3 -c '$META_PY'")
  SRC="$ONESRM_REMOTE:$ONESRM_CONTAINER:$CONTAINER_DB"
  APP_IMAGE=unknown
  APP_REV=unknown
  read -r APP_IMAGE APP_REV <<<"$($SSH "$ONESRM_REMOTE" \
    "docker inspect -f '{{.Config.Image}} {{index .Config.Labels \"org.opencontainers.image.revision\"}}' $ONESRM_CONTAINER" \
    2>/dev/null || echo 'unknown unknown')"
  APP_IMAGE=${APP_IMAGE:-unknown}
  APP_REV=${APP_REV:-unknown}
fi
read -r INTEGRITY USERS SCHEMA PLAIN_BYTES SQLITE_V <<<"$(printf '%s' "$META" | python3 -c '
import json, sys
m = json.loads(sys.stdin.read())
print(m["integrity"], m["users"], m["schema_version"], m["bytes"], m["sqlite"])')"
[ "$INTEGRITY" = ok ] || die "integrity_check on the snapshot: $INTEGRITY"
[ "$USERS" -gt 0 ] || die "snapshot has 0 users — refusing to publish an empty DB"

ART="$BACKUP_DEST/srm-$TS.db.enc"
snapshot_stream | openssl enc -aes-256-cbc -pbkdf2 -iter "$OPENSSL_ITER" -salt \
  -pass file:"$BACKUP_KEY_FILE" > "$ART.part"
mv "$ART.part" "$ART"

CIPHER_SHA=$(sha256sum "$ART" | cut -d' ' -f1)
CIPHER_BYTES=$(stat -c %s "$ART")
# Prove the artifact is what the snapshot was: decrypt back and compare.
read -r PLAIN_SHA DECRYPTED_BYTES <<<"$(openssl enc -d -aes-256-cbc -pbkdf2 -iter "$OPENSSL_ITER" \
  -pass file:"$BACKUP_KEY_FILE" -in "$ART" | python3 -c '
import hashlib, sys
h = hashlib.sha256(); n = 0
for chunk in iter(lambda: sys.stdin.buffer.read(1 << 20), b""):
    h.update(chunk); n += len(chunk)
print(h.hexdigest(), n)')"
[ "$DECRYPTED_BYTES" = "$PLAIN_BYTES" ] || die "decrypted $DECRYPTED_BYTES bytes but the snapshot measured $PLAIN_BYTES"
[ ${#PLAIN_SHA} -eq 64 ] || die "decrypt produced no sha256 — wrong key or corrupt artifact"

write_json "$ART.manifest.json" \
  captured_at="$STARTED" source="$SRC" app_revision="$APP_REV" app_image="$APP_IMAGE" \
  schema_version="$SCHEMA" plaintext_sha256="$PLAIN_SHA" ciphertext_sha256="$CIPHER_SHA" \
  plaintext_bytes="$PLAIN_BYTES" ciphertext_bytes="$CIPHER_BYTES" key_id="$KEY_ID" \
  openssl_version="$OPENSSL_V" sqlite_version="$SQLITE_V" iter="$OPENSSL_ITER" \
  script="onesrm-db-backup.sh v2"

retain
echo "backup: ok $ART ($CIPHER_BYTES bytes, schema $SCHEMA, users $USERS, ${SECONDS}s)"
if [ "$MODE" = --selftest ]; then
  cat "$ART.manifest.json"
fi
