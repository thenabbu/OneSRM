#!/usr/bin/env bash
# Canonical v3 of the off-host OneSRM DB backup. Runs on the LAB host (the box
# that owns the destination) and pulls from the oclab VPS over ssh.
#
#   onesrm-db-backup.sh              snapshot oracle:onesrm, encrypt, verify, publish
#   onesrm-db-backup.sh --check      read-only age/recovery check, exit 1 when stale
#   onesrm-db-backup.sh --selftest   same boundary on a local WAL fixture (no ssh)
#
# Optional missed-ping alert: if $RECOVERY_DIR/backup-ping-url (or
# $PING_URL_FILE) holds a URL, each run pings it — status=up on publish,
# status=down with the error otherwise. The ping never changes the exit code.
#
# The snapshot is encrypted ON THE APP HOST, inside the same ssh command that
# reads it: `docker exec ... cat | age -r <recipient>`. Only ciphertext crosses
# the wire or is written by the lab. The age identity never exists on the app
# host; it lives in RECOVERY_DIR (mode 700), and a copy must live off-host.
#
# A published file is not a success. Success = exit 0 AND status.json ok=true
# AND the weekly onesrm-db-restore-drill.sh booted it.
set -Eeuo pipefail

BACKUP_DEST=${BACKUP_DEST:-/opt/data/backups/srm}
RECOVERY_DIR=${RECOVERY_DIR:-/opt/data/recovery/onesrm}
BACKUP_IDENTITY_FILE=${BACKUP_IDENTITY_FILE:-$RECOVERY_DIR/backup.agekey}
RETENTION_DAYS=${RETENTION_DAYS:-14}
MAX_AGE_HOURS=${MAX_AGE_HOURS:-26}       # 24 h cadence + 2 h scheduler retry margin
ONESRM_CONTAINER=${ONESRM_CONTAINER:-onesrm}
ONESRM_REMOTE=${ONESRM_REMOTE:-oracle}
ONESRM_SSH=${ONESRM_SSH:-ssh -o BatchMode=yes -o ConnectTimeout=10}
AGE=${AGE_BIN:-age}
AGE_KEYGEN=${AGE_KEYGEN_BIN:-age-keygen}
CONTAINER_DB=${ONESRM_CONTAINER_DB:-/app/data/srm.db}
CONTAINER_SNAP=${ONESRM_CONTAINER_SNAP:-/tmp/onesrm-snapshot.db}
CONTAINER_META=${ONESRM_CONTAINER_META:-/tmp/onesrm-snapshot.json}

MODE=${1:-}
case "$MODE" in --selftest|--check|"") ;; *) echo "usage: $0 [--check|--selftest]" >&2; exit 2 ;; esac

WORK=$(mktemp -d "${TMPDIR:-/tmp}/onesrm-backup.XXXXXX")
TS=$(TZ=Asia/Kolkata date +%Y%m%d-%H%M%S)
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
SECONDS=0
ERRMSG=""
STEP=preflight
RECIPIENT=""
RECIPIENT_ID=""
AGE_V=""
CIPHER_SHA=""
CIPHER_BYTES=0
PUBLISHED_ART=""
WORK_REMOVED=0

if [ "$MODE" = --selftest ]; then
  # a selftest must never touch the production destination or recovery dir
  BACKUP_DEST=${SELFTEST_DEST:-$WORK/dest}
  RECOVERY_DIR=${SELFTEST_RECOVERY:-$WORK/recovery}
  BACKUP_IDENTITY_FILE=$RECOVERY_DIR/backup.agekey
  ONESRM_REMOTE=selftest
  ONESRM_CONTAINER=selftest
  CONTAINER_DB=$WORK/fixture.db
  mkdir -p "$WORK/apphost"
  CONTAINER_SNAP=$WORK/apphost/snapshot.db
  CONTAINER_META=$WORK/apphost/snapshot.json
  mkdir -p "$WORK/bin"
  cat > "$WORK/bin/docker" <<'DOCKER_EOF'
#!/bin/sh
# fake docker for --selftest: run the same command locally, ignore the container
case "$1" in
  exec)
    shift
    [ "${1:-}" = "-i" ] && shift
    shift
    exec "$@" ;;
  inspect) printf 'selftest selftest\n' ;;
  *) echo "fake docker: unsupported: $*" >&2; exit 2 ;;
esac
DOCKER_EOF
  chmod 755 "$WORK/bin/docker"
  PATH=$WORK/bin:$PATH
fi
STATUS_FILE=$BACKUP_DEST/status.json
STATE_FILE=$BACKUP_DEST/state.json
STAGE=$BACKUP_DEST/.staging

die() { ERRMSG=$*; printf 'backup: %s\n' "$*" >&2; exit 1; }
# A step name, never BASH_COMMAND: a command line can carry paths and secrets.
trap 'ERRMSG="step ${STEP} failed (exit $?)"' ERR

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

read_last_good() {  # prints last_success_at|captured_at|artifact (state, else newest manifest)
  python3 - "$STATE_FILE" "$BACKUP_DEST" <<'PY'
import glob, json, os, sys
state, dest = sys.argv[1], sys.argv[2]
data = None
try:
    with open(state, encoding="utf-8") as f:
        data = json.load(f)
except Exception:
    pass
if not data:
    mans = sorted(glob.glob(os.path.join(dest, "srm-*.db.age.manifest.json")),
                  key=os.path.getmtime, reverse=True)
    for m in mans:
        try:
            j = json.load(open(m, encoding="utf-8"))
        except Exception:
            continue
        if j.get("complete") is True:
            data = {"artifact": m[:-len(".manifest.json")],
                    "last_success_at": j.get("published_at"),
                    "captured_at": j.get("captured_at")}
            break
if data and data.get("artifact") and os.path.isfile(data["artifact"]):
    print(f'{data.get("last_success_at") or ""}|{data.get("captured_at") or ""}|{data["artifact"]}')
else:
    print("||")
PY
}

snapshot_age() {  # snapshot_age ISO_TS -> integer seconds, empty when unset
  [ -n "${1:-}" ] || return 0
  python3 - "$1" <<'PY'
import datetime as dt, sys
t = dt.datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00"))
print(max(0, int((dt.datetime.now(dt.timezone.utc) - t).total_seconds())))
PY
}

finish() {
  rc=$?
  trap - ERR   # the cleanup ssh below fails whenever the VPS is unreachable; it must not overwrite the real cause
  set +e
  if [ "$MODE" = --check ]; then rm -rf "$WORK"; exit "$rc"; fi
  [ "$rc" -ne 0 ] && [ -z "$ERRMSG" ] && ERRMSG="exit $rc"
  # a soft failure after the artifact moved but before its manifest is not a restore point
  if [ -n "$PUBLISHED_ART" ] && [ ! -f "$PUBLISHED_ART.manifest.json" ]; then
    rm -f "$PUBLISHED_ART"
    PUBLISHED_ART=""
  fi
  rm -f "$STAGE"/*.part 2>/dev/null
  if [ "$MODE" != --selftest ]; then
    # never leave a plaintext snapshot on the app host, whatever happened
    $ONESRM_SSH "$ONESRM_REMOTE" "docker exec $ONESRM_CONTAINER rm -f $CONTAINER_SNAP $CONTAINER_META" >/dev/null 2>&1
  fi
  IFS="|" read -r LAST_SUCCESS LAST_CAPTURED _ <<<"$(read_last_good)"
  SNAPSHOT_AGE=$(snapshot_age "$LAST_CAPTURED" 2>/dev/null) || SNAPSHOT_AGE=""
  mkdir -p "$(dirname "$STATUS_FILE")"
  OK=$([ "$rc" -eq 0 ] && [ -n "$PUBLISHED_ART" ] && echo true || echo false)
  write_json "$STATUS_FILE" attempt_at="$STARTED" finished_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    ok="$OK" \
    artifact="$PUBLISHED_ART" format="age-x25519-v1" sha256="$CIPHER_SHA" bytes="$CIPHER_BYTES" \
    duration_s="$SECONDS" snapshot_age_s="$SNAPSHOT_AGE" last_success_at="$LAST_SUCCESS" \
    error="$ERRMSG" recipient="$RECIPIENT" recipient_id="$RECIPIENT_ID"
  # optional missed-ping (dead-man) ping; a failed ping never changes the result
  PING_FILE=${PING_URL_FILE:-$RECOVERY_DIR/backup-ping-url}
  PING_URL=""
  if [ -r "$PING_FILE" ]; then PING_URL=$(head -n1 "$PING_FILE" | tr -d '\r\n '); fi
  if [ -n "$PING_URL" ]; then
    if [ "$OK" = true ]; then
      PING_STATUS=up; PING_MSG="published $(basename "$PUBLISHED_ART")"
    else
      PING_STATUS=down; PING_MSG="failed: ${ERRMSG:-exit $rc}"
    fi
    curl -fsS --max-time 10 -G "$PING_URL" --data-urlencode "status=$PING_STATUS" \
      --data-urlencode "msg=$PING_MSG" -o /dev/null 2>/dev/null || true
  fi
  rm -rf "$WORK"
  exit "$rc"
}
trap finish EXIT

guard_identity() {
  if [ "$MODE" = --selftest ] && [ ! -f "$BACKUP_IDENTITY_FILE" ]; then
    mkdir -p "$RECOVERY_DIR"
    chmod 700 "$RECOVERY_DIR"
    (umask 077; "$AGE_KEYGEN" -o "$BACKUP_IDENTITY_FILE" >/dev/null 2>&1) \
      || die "age-keygen failed to create $BACKUP_IDENTITY_FILE"
    chmod 600 "$BACKUP_IDENTITY_FILE"
    echo "backup: selftest generated a throwaway identity at $BACKUP_IDENTITY_FILE"
  fi
  [ -r "$BACKUP_IDENTITY_FILE" ] || die "identity file $BACKUP_IDENTITY_FILE missing — age-keygen -o it, keep it in $RECOVERY_DIR (700) and copy it off-host"
  mode=$(stat -c %a "$BACKUP_IDENTITY_FILE")
  case "$mode" in 600|400) ;; *) die "identity file $BACKUP_IDENTITY_FILE is mode $mode — chmod 600" ;; esac
  idir=$(dirname "$BACKUP_IDENTITY_FILE")
  dirmode=$(stat -c %a "$idir")
  [ $((8#$dirmode & 077)) -eq 0 ] || die "identity directory $idir is mode $dirmode — chmod 700 (group/other must have no access)"
  case "$BACKUP_IDENTITY_FILE" in "$BACKUP_DEST"/*) die "identity must not live inside BACKUP_DEST ($BACKUP_DEST)" ;; esac
  command -v "$AGE" >/dev/null 2>&1 || die "age binary not found: $AGE"
  command -v "$AGE_KEYGEN" >/dev/null 2>&1 || die "age-keygen binary not found: $AGE_KEYGEN"
  RECIPIENT=$("$AGE_KEYGEN" -y "$BACKUP_IDENTITY_FILE") || die "cannot derive a recipient from $BACKUP_IDENTITY_FILE — not an age identity"
  case "$RECIPIENT" in age1*) ;; *) die "derived recipient is not an age1... public key" ;; esac
  RECIPIENT_ID=$(printf '%s' "$RECIPIENT" | sha256sum | cut -d' ' -f1)
  AGE_V=$("$AGE" --version)
  # a replaced identity cannot decrypt the existing artifacts, so rotation is deliberate
  prev_mf=$(ls -1t "$BACKUP_DEST"/srm-*.db.age.manifest.json 2>/dev/null | head -1) || true
  if [ -n "$prev_mf" ]; then
    prev_rec=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("recipient",""))' "$prev_mf" 2>/dev/null) || true
    if [ -n "$prev_rec" ] && [ "$prev_rec" != "$RECIPIENT" ] && [ "${ALLOW_KEY_ROTATION:-0}" != 1 ]; then
      die "recipient changed ${prev_rec:0:20}… -> ${RECIPIENT:0:20}… — re-verify the new identity against the off-host copy, then re-run with ALLOW_KEY_ROTATION=1"
    fi
  fi
}

# Snapshot through the SQLite online-backup API and report what it measured.
# Prints one JSON line. No single quotes: the text is embedded in a remote '-c'.
META_PY='
import json, os, sqlite3, sys
live = sys.argv[1] if len(sys.argv) > 1 else "/app/data/srm.db"
snap = sys.argv[2] if len(sys.argv) > 2 else "/tmp/onesrm-snapshot.db"
if os.path.exists(snap):
    os.remove(snap)
s = sqlite3.connect(live, timeout=30)
d = sqlite3.connect(snap)
s.backup(d)
d.close()
s.close()
c = sqlite3.connect(snap)
def rows(table):
    try:
        return c.execute("select count(*) from " + table).fetchone()[0]
    except sqlite3.Error:
        return None
print(json.dumps({
    "integrity": c.execute("pragma integrity_check").fetchone()[0],
    "users": rows("users"),
    "faculty": rows("faculty"),
    "helper": rows("helper_cache"),
    "schema_version": c.execute("select coalesce(max(version),0) from schema_version").fetchone()[0],
    "bytes": os.path.getsize(snap),
    "sqlite": sqlite3.sqlite_version,
    "journal": c.execute("pragma journal_mode").fetchone()[0],
}))
'

remote_run() {
  if [ "$MODE" = --selftest ]; then sh -c "$1"; else $ONESRM_SSH "$ONESRM_REMOTE" "$1"; fi
}

retain() {
  newest=$(ls -1t "$BACKUP_DEST"/srm-*.db.age 2>/dev/null | head -1) || true
  [ -n "$newest" ] || return 0
  find "$BACKUP_DEST" -maxdepth 1 -name 'srm-*.db.age' -mtime "+$RETENTION_DAYS" -print0 \
    | while IFS= read -r -d '' f; do
        [ "$f" = "$newest" ] && continue   # the newest artifact is never pruned
        echo "backup: prune $f"
        rm -f "$f" "$f.manifest.json" "$f.drill-status.json"
      done
  find "$STAGE" -maxdepth 1 -type f -mtime +1 -delete 2>/dev/null || true
}

if [ "$MODE" = --check ]; then
  STEP=check
  python3 - "$STATE_FILE" "$BACKUP_DEST" "$MAX_AGE_HOURS" <<'PY'
import datetime as dt, glob, json, os, sys
state, dest, maxh = sys.argv[1], sys.argv[2], float(sys.argv[3])
data, why = None, ""
try:
    with open(state, encoding="utf-8") as f:
        data = json.load(f)
except Exception:
    pass
if not data:
    for m in sorted(glob.glob(os.path.join(dest, "srm-*.db.age.manifest.json")),
                    key=os.path.getmtime, reverse=True):
        try:
            j = json.load(open(m, encoding="utf-8"))
        except Exception:
            continue
        if j.get("complete") is True:
            data = {"artifact": m[:-len(".manifest.json")], "captured_at": j.get("captured_at"),
                    "last_success_at": j.get("published_at")}
            break
if not data:
    why = "no complete backup manifest and no state.json"
else:
    art = data.get("artifact") or ""
    man = art + ".manifest.json"
    if not art or not os.path.isfile(art):
        why = "artifact missing: " + (art or "<none>")
    elif not os.path.isfile(man):
        why = "manifest missing: " + man
    else:
        try:
            cap = dt.datetime.fromisoformat(str(data.get("captured_at")).replace("Z", "+00:00"))
            age = (dt.datetime.now(dt.timezone.utc) - cap).total_seconds()
        except Exception:
            why = "manifest has no parseable captured_at"
        else:
            if age > maxh * 3600:
                why = f"snapshot age {int(age)}s exceeds {maxh:g}h"
            else:
                print(json.dumps({"ok": True, "artifact": art,
                                  "last_success_at": data.get("last_success_at"),
                                  "snapshot_age_s": int(age)}))
                sys.exit(0)
print(json.dumps({"ok": False, "error": why}))
sys.exit(1)
PY
  exit $?
fi

mkdir -p "$BACKUP_DEST" "$STAGE"
chmod 700 "$STAGE"
STEP=identity
guard_identity
if [ "$MODE" != --selftest ]; then
  STEP=apphost
  remote_run 'command -v age >/dev/null' || die "age is not installed on $ONESRM_REMOTE — sudo apt-get install -y age"
fi

if [ "$MODE" = --selftest ]; then
  STEP=fixture
  python3 - "$CONTAINER_DB" <<'PY'
import os, sqlite3, sys
path = sys.argv[1]
if os.path.exists(path):
    os.remove(path)
c = sqlite3.connect(path)
c.execute("pragma journal_mode=wal")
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
c.executemany("insert into users(netid) values (?)", [("fixture0001",), ("fixture0002",)])
c.execute("insert into helper_cache(key, payload) values ('fixture-key', 'fixture-payload')")
c.execute("insert into faculty(id, name_norm, department_code) values (1, 'fixture faculty', 'CSE')")
c.execute("insert into faculty_rooms(faculty_id, room, block) values (1, 'F-101', 'A')")
c.execute("insert into faculty_taught(faculty_id, subject) values (1, 'fixture subject')")
c.commit()
# Leave the WAL uncheckpointed: os._exit skips sqlite's close-time checkpoint.
os._exit(0)
PY
  echo "backup: selftest WAL fixture $CONTAINER_DB"
fi

STEP=snapshot
if [ "$MODE" = --selftest ]; then
  META=$(python3 -c "$META_PY" "$CONTAINER_DB" "$CONTAINER_SNAP")
else
  META=$(remote_run "docker exec $ONESRM_CONTAINER python3 -c '$META_PY' $CONTAINER_DB $CONTAINER_SNAP")
fi
read -r INTEGRITY USERS FACULTY HELPERS SCHEMA PLAIN_BYTES SQLITE_V JOURNAL <<<"$(printf '%s' "$META" | python3 -c '
import json, sys
m = json.loads(sys.stdin.read())
print(m["integrity"], m["users"], m["faculty"], m["helper"], m["schema_version"], m["bytes"], m["sqlite"], m["journal"])')"
[ "$INTEGRITY" = ok ] || die "integrity_check on the snapshot: $INTEGRITY"
[ "$USERS" -gt 0 ] || die "snapshot has 0 users — refusing to publish an empty DB"

if [ "$MODE" = --selftest ]; then
  SRC="selftest:fixture"
  APP_IMAGE=selftest
  APP_REV=selftest
else
  STEP=apphost
  SRC="$ONESRM_REMOTE:$ONESRM_CONTAINER:$CONTAINER_DB"
  read -r APP_IMAGE APP_REV <<<"$(remote_run "docker inspect -f '{{.Config.Image}} {{index .Config.Labels \"org.opencontainers.image.revision\"}}' $ONESRM_CONTAINER" 2>/dev/null || echo 'unknown unknown')"
  APP_IMAGE=${APP_IMAGE:-unknown}
  APP_REV=${APP_REV:-unknown}
fi

ART="$BACKUP_DEST/srm-$TS.db.age"
MF="$ART.manifest.json"
STAGE_ART="$STAGE/$(basename "$ART").part"
STAGE_MF="$STAGE/$(basename "$MF").part"

STEP=transfer
# The app host encrypts before the bytes leave it; only ciphertext reaches this host.
remote_run "docker exec $ONESRM_CONTAINER cat $CONTAINER_SNAP | $AGE -r '$RECIPIENT'" > "$STAGE_ART"
[ -s "$STAGE_ART" ] || die "no ciphertext received"
CIPHER_SHA=$(sha256sum "$STAGE_ART" | cut -d' ' -f1)
CIPHER_BYTES=$(stat -c %s "$STAGE_ART")

STEP=verify
# age authenticates the container; this also proves the recovery identity matches.
read -r PLAIN_SHA DECRYPTED_BYTES <<<"$("$AGE" -d -i "$BACKUP_IDENTITY_FILE" "$STAGE_ART" | python3 -c '
import hashlib, sys
h = hashlib.sha256(); n = 0
for chunk in iter(lambda: sys.stdin.buffer.read(1 << 20), b""):
    h.update(chunk); n += len(chunk)
print(h.hexdigest(), n)')"
[ "$DECRYPTED_BYTES" = "$PLAIN_BYTES" ] || die "decrypted $DECRYPTED_BYTES bytes but the snapshot measured $PLAIN_BYTES"
[ ${#PLAIN_SHA} -eq 64 ] || die "decrypt produced no sha256 — wrong recipient or corrupt artifact"

PUBLISHED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
STEP=publish
# The manifest is written last and carries complete=true, so a killed upload
# leaves either a .part (invisible) or an artifact no restore will accept.
write_json "$STAGE_MF" complete=true format="age-x25519-v1" \
  captured_at="$STARTED" published_at="$PUBLISHED_AT" source="$SRC" \
  app_revision="$APP_REV" app_image="$APP_IMAGE" schema_version="$SCHEMA" users="$USERS" \
  faculty_rows="$FACULTY" helper_rows="$HELPERS" plaintext_sha256="$PLAIN_SHA" \
  ciphertext_sha256="$CIPHER_SHA" plaintext_bytes="$PLAIN_BYTES" ciphertext_bytes="$CIPHER_BYTES" \
  recipient="$RECIPIENT" recipient_id="$RECIPIENT_ID" age_version="$AGE_V" \
  sqlite_version="$SQLITE_V" journal_mode="$JOURNAL" script="onesrm-db-backup.sh v3"
mv "$STAGE_ART" "$ART"
mv "$STAGE_MF" "$MF"
PUBLISHED_ART="$ART"
write_json "$STATE_FILE" last_success_at="$PUBLISHED_AT" captured_at="$STARTED" \
  artifact="$ART" sha256="$CIPHER_SHA" bytes="$CIPHER_BYTES" duration_s="$SECONDS" \
  schema_version="$SCHEMA" users="$USERS"

STEP=retain
retain
echo "backup: ok $ART ($CIPHER_BYTES bytes, schema $SCHEMA, users $USERS, ${SECONDS}s)"
if [ "$MODE" = --selftest ]; then
  cat "$MF"
fi
