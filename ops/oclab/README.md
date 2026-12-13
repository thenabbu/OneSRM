# ops/oclab — what runs on the oclab host

`oclab` is the Oracle Always Free VPS that runs production
(`srm.200871.xyz`). Files here are installed on that host, not in a
container. The repo copy exists so a rebuilt host gets the same files back.

## onesrm-deploy (the CI deploy surface)

The forced command the deploy key may run. It is the only program that key can
execute, so a missing or stale copy here means CI cannot deploy at all.

Verbs: `status`, `verify`, `tenants`, `deploy <x.y.z>`, `deploy-dev <sha>`,
`obs-apply <sha>`.

Install on the host:

```bash
scp ops/oclab/onesrm-deploy.sh oracle:/tmp/onesrm-deploy
ssh oracle 'sudo install -m 755 /tmp/onesrm-deploy /usr/local/bin/onesrm-deploy'
```

Verify (both are read-only):

```bash
ssh oracle 'SSH_ORIGINAL_COMMAND=status /usr/local/bin/onesrm-deploy'
ssh oracle 'SSH_ORIGINAL_COMMAND=verify /usr/local/bin/onesrm-deploy'
```

A healthy `status` prints `deployed=<version>` and a 40-hex `revision`. A
healthy `verify` ends with `HSTS present (the app still trusts the edge secret)`.

The key that may run it lives in `ubuntu`'s `authorized_keys` with
`restrict,command="/usr/local/bin/onesrm-deploy"`.

## onesrm-obs-apply (observability config, separately versioned)

`onesrm-deploy obs-apply <sha>` execs `/usr/local/bin/onesrm-obs-apply.sh`,
which activates the observability bundle committed at that SHA. It is config
only: it recreates `prometheus`, `alertmanager` and `grafana` with `--no-deps`,
never the app services, and never deletes a volume.

```bash
scp ops/oclab/obs/docker-compose.obs.yml ops/oclab/onesrm-obs-apply.sh oracle:/tmp/
ssh oracle 'sudo install -m 644 /tmp/docker-compose.obs.yml /docker/onesrm/docker-compose.obs.yml'
ssh oracle 'sudo install -m 755 /tmp/onesrm-obs-apply.sh /usr/local/bin/onesrm-obs-apply.sh'

# apply the bundle at a commit, then roll back by applying the previous one
ssh oracle 'SSH_ORIGINAL_COMMAND="obs-apply <git-sha>" /usr/local/bin/onesrm-deploy'
```

`ops/oclab/obs/docker-compose.obs.yml` is the VPS topology fragment merged onto
`/docker/onesrm/docker-compose.yml`; `ops/observability/docker-compose.yml` is
the self-host example and is not what the box runs. Each apply leaves a config
backup at `/docker/onesrm/obs.bak-<UTC stamp>` (secrets excluded). Reference:
[docs/runbook.md](../../docs/runbook.md#config-only-apply-and-rollback-obs-apply).

## onesrm-push-tick (class-reminder tick)

Drives `POST /internal/push/tick` once per minute from the box itself.
It replaces the Hermes cron job and the cron-job.org job of the same name,
and both of those stay disabled as fallbacks. Reference:
[docs/push.md](../../docs/push.md#tick-scheduler-live-cron-on-oclab).

Install on the host:

```bash
scp ops/oclab/onesrm-push-tick.sh oracle:/tmp/
scp ops/oclab/onesrm-push-tick.cron oracle:/tmp/
ssh oracle 'sudo install -m 755 /tmp/onesrm-push-tick.sh /usr/local/bin/onesrm-push-tick.sh'
ssh oracle 'sudo install -m 644 -o root -g root /tmp/onesrm-push-tick.cron /etc/cron.d/onesrm-push-tick'
```

Make sure that the install works:

```bash
ssh oracle 'sudo /usr/local/bin/onesrm-push-tick.sh; echo $?; sudo tail -2 /var/log/onesrm-push-tick.log'
```

A healthy line looks like this:

```
2026-11-27T07:46:01+05:30 200 {"audited":0,...,"mode":"live","ok":true,...}
```

`mode` must be `live` in production, and `ok` must be `true`. An `audited`
count of 0 means that no device has reminders switched on, which is data
rather than a fault.

## onesrm-db-backup (encrypted off-host DB copy, v2)

Runs on the **lab host** — the box that owns `/opt/data/backups/srm` — not on
oracle. It snapshots `/app/data/srm.db` inside the oclab `onesrm` container with
the SQLite online-backup API, streams the plaintext through `openssl` on the lab
side, and keeps only the ciphertext:

```
/opt/data/backups/srm/srm-<TS>.db.enc
/opt/data/backups/srm/srm-<TS>.db.enc.manifest.json
/opt/data/backups/srm/status.json
```

The pre-v2 script (`/opt/data/scripts/onesrm-db-backup.sh`) stays in place as
the rollback: point the scheduler back at it and delete nothing, its `.db`
prune pattern cannot touch the `.enc` artifacts.

Install (on the lab host, from a repo checkout):

```bash
sudo -S -p '' install -m 755 ops/oclab/onesrm-db-backup.sh /usr/local/bin/onesrm-db-backup.sh
sudo -S -p '' install -m 755 ops/oclab/onesrm-db-restore-drill.sh /usr/local/bin/onesrm-db-restore-drill.sh
```

Key — generate once, never commit it, and put a copy **outside this host**:

```bash
install -d -m 700 /opt/data/keys
openssl rand -hex 32 > /opt/data/keys/onesrm-backup.key
chmod 600 /opt/data/keys/onesrm-backup.key
# then copy the file into the password manager. An empty-host restore starts
# from that copy, so a key that exists only on the lab is not a recovery plan.
```

The script refuses a key inside `BACKUP_DEST`, a group/world-readable key, a
key file that is not exactly 64 hex characters, a snapshot that fails
`pragma integrity_check`, and a snapshot with zero users. `key_id` in the
manifest and in `status.json` is `sha256(keyfile)` — the key itself never
leaves the host and is never printed. A `key_id` that differs from the newest
manifest's stops the run; after re-verifying the new key against the off-host
copy, re-run once with `ALLOW_KEY_ROTATION=1`.

Schedule — the 04:15 IST slot is already taken by a live Hermes cron job:
`13d03e073334` (`onesrm-db-backup`, `15 4 * * *`, Asia/Kolkata). It runs the
pre-v2 `/opt/data/scripts/onesrm-db-backup.sh` today, and that script publishes
plaintext `.db` files under `/opt/data/backups/srm`. Read the job with
`hermes cron list`, or read `$HERMES_HOME/cron/jobs.json`. Jobs run inside the
Hermes container, where `/opt/data` is the host's `/home/nabbu/.hermes` and
`/usr/local/bin` is the container's own.

Cutover — repoint that one job at the v2 script. Never install a second 04:15
writer: two writers race on `status.json`, on retention and on the artifact set.

```bash
# 1. the key first (Key above); /opt/data/keys does not exist yet on this host.
#    Without it the v2 script exits 1 before it opens a snapshot.
# 2. copy v2 beside the v1 script, so rollback stays a one-line edit
install -m 755 ops/oclab/onesrm-db-backup.sh /opt/data/scripts/onesrm-db-backup-v2.sh
# 3. repoint the live job. --script takes a filename under $HERMES_HOME/scripts/
#    and the edit is rejected until that file exists.
hermes cron edit 13d03e073334 --script onesrm-db-backup-v2.sh
# 4. force one run, then require exit 0, ok=true and an encrypted artifact
hermes cron run 13d03e073334
hermes cron runs 13d03e073334
cat /opt/data/backups/srm/status.json
# 5. only after that green run. v2 prunes `.enc` artifacts only, so the plaintext
#    set it inherits stops being pruned. Apply the same 14-day rule by hand.
find /opt/data/backups/srm -maxdepth 1 -name 'srm-*.db' -mtime +14 -delete
# rollback: hermes cron edit 13d03e073334 --script onesrm-db-backup.sh
```

Host-scheduler alternative — only if the backup must live outside Hermes. Pause
job `13d03e073334` first (`hermes cron pause 13d03e073334`), or the two writers
collide. `.env` is not read by cron, so pin the timezone. These lines use host
paths, not the container's:

```cron
CRON_TZ=Asia/Kolkata
15 4 * * * root BACKUP_KEY_FILE=/home/nabbu/.hermes/keys/onesrm-backup.key /usr/local/bin/onesrm-db-backup.sh >> /var/log/onesrm-db-backup.log 2>&1
```

Post-cutover option, not a second writer at 04:15: a 16:15 run takes RPO from
24 h to 12 h. Add it only after the 04:15 cutover runs green, and guard both
lines with `flock -n`. The script holds no lock, so two overlapping runs share
`status.json`, retention and the artifact set.

Alerting stays with the scheduler wrapper: it pages on a non-zero exit and on a
`status.json` whose `ok` has gone stale. The script itself only tells the truth
in that file (atomic temp + `mv`), it does not notify.

A local file alone never counts as remote success. The job exiting 0 says the
artifact decrypts back to the snapshot it was cut from; only the drill below
says the app can boot on it.

## onesrm-db-restore-drill (weekly, isolated)

```bash
# decrypt + verify + boot the image with --network none against a temp data dir
/usr/local/bin/onesrm-db-restore-drill.sh /opt/data/backups/srm/srm-<TS>.db.enc

# artifact checks only (no docker, e.g. on a rebuild or a CI box)
/usr/local/bin/onesrm-db-restore-drill.sh <artifact> --no-boot
```

Weekly (Sunday), and again after any schema or key change. It fails on a
ciphertext/plaintext sha mismatch (tampered or truncated object), a bad
`integrity_check`, zero users, a schema that differs from the manifest, or a
missing migration-21/22 table (`helper_cache`; `faculty*`). In the boot arm it
mounts only its own mode-700 temp dir onto `/app/data`, never a
`/docker/onesrm` volume, and requires `/healthz` 200 from inside the throwaway
container. It prints `DRILL PASS`, the elapsed RTO and the snapshot age.

`ONESRM_IMAGE` overrides the image. The default is
`ghcr.io/thenabbu/onesrm:<VERSION>` when run from a checkout
(`../../VERSION` beside the script) and `ghcr.io/thenabbu/onesrm:latest` once
installed in `/usr/local/bin`, where no checkout exists. Each run writes
`<artifact>.drill-status.json` beside the artifact (`attempt_at`, `ok`,
`last_success_at`, `error`) — that file, not stdout, is what an alert reads.
