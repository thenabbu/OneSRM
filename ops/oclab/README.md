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
never the app services, and never deletes a volume. It serializes on
`/docker/onesrm/.obs-apply.lock`, validates the candidate with the pinned
`promtool`/`amtool` before touching live files, verifies the loaded state after,
and restores plus re-verifies the retained bundle on any failure.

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

## onesrm-public-probe (runs OFF oclab)

The public service probe. Despite living in this directory, it is the one file
here that must **not** be installed on oclab: it watches `srm.200871.xyz` from
outside, so a dead OneSRM host cannot silence it. It runs on the lab host today
(the active Hermes host, not the retired lab).

`docs/runbook.md#independent-checks-off-box-probe-and-watchdog` is the only copy
of the commands: the systemd timer install, the `/etc/cron.d` fallback you run
instead of it (never both), the operator topic file, and the three-line check
that the probe is healthy before you trust it. It also covers the state file,
the exit codes and the heartbeat timing.
## onesrm-db-backup (age-encrypted off-host DB copy, v3)

Runs on the **lab host** — the box that owns `/opt/data/backups/srm` — not on
oracle. It snapshots `/app/data/srm.db` inside the oclab `onesrm` container with
the SQLite online-backup API, and the **app host encrypts it before the bytes
leave**: the same ssh command pipes the snapshot through `age -r <recipient>`,
so only ciphertext crosses ssh or is written by the lab.

```
/opt/data/backups/srm/srm-<TS>.db.age
/opt/data/backups/srm/srm-<TS>.db.age.manifest.json
/opt/data/backups/srm/srm-<TS>.db.age.drill-status.json
/opt/data/backups/srm/status.json
/opt/data/backups/srm/state.json
```

The plaintext snapshot exists only in the container's `/tmp` for the duration of
a run; the exit trap deletes it on success and failure. The age identity never
exists on the app host — only the public recipient is passed in the ssh
command.

Install `age` on **both** ends (Ubuntu 24.04 / Debian 13 ship 1.2.x):

```bash
sudo apt-get install -y age
age --version
```

Install the scripts (on the lab host, from a repo checkout):

```bash
sudo -S -p '' install -m 755 ops/oclab/onesrm-db-backup.sh /usr/local/bin/onesrm-db-backup.sh
sudo -S -p '' install -m 755 ops/oclab/onesrm-db-restore-drill.sh /usr/local/bin/onesrm-db-restore-drill.sh
```

Recovery identity — generate once, never commit it, and put a copy **outside
this host**:

```bash
install -d -m 700 /opt/data/recovery/onesrm
age-keygen -o /opt/data/recovery/onesrm/backup.agekey
chmod 600 /opt/data/recovery/onesrm/backup.agekey
age-keygen -y /opt/data/recovery/onesrm/backup.agekey   # public recipient, safe to record
# copy the identity file into the password manager / offline vault.
# An empty-host restore starts from that copy; an identity that exists only
# on the lab is not a recovery plan.
```

The script refuses an identity inside `BACKUP_DEST`, a group/other-accessible
directory, a file not mode 600/400, a snapshot that fails `pragma
integrity_check`, and a snapshot with 0 users. The manifest records `recipient`
and `recipient_id` (`sha256(recipient)`). A recipient that differs from the
newest `.db.age` manifest stops the run; after re-verifying the new identity
against the off-host copy, re-run once with `ALLOW_KEY_ROTATION=1`. Keep the
old identity while old artifacts exist — the new one cannot decrypt them.

Publication is staged under `/opt/data/backups/srm/.staging/`. The artifact is
renamed into place first and the manifest last; the manifest carries
`complete: true`. A restore point is an artifact **plus** a complete manifest.
A killed upload leaves a `.part` (invisible to restore) or an artifact with no
manifest; both are refused.

Status and clocks:

- `status.json` — `attempt_at`, `finished_at`, `ok`, `artifact` (null unless
  published), `sha256`, `bytes`, `duration_s`, `snapshot_age_s`,
  `last_success_at`, `recipient`, `error`.
- `state.json` — written only after publication. A failed run never touches it,
  so `last_success_at` cannot be reset by a failure, a busy DB or a partial
  artifact. `snapshot_age_s` in `status.json` is the age of the newest complete
  restore point, so a failure shows staleness without claiming success.
- `onesrm-db-backup.sh --check` — read-only independent age check. It reads
  `state.json` (falling back to the newest complete manifest), prints one JSON
  line, and exits 1 when the pair is missing or older than `MAX_AGE_HOURS`
  (default 26 = 24 h cadence + 2 h scheduler retry margin). Wire the scheduler
  to page on a non-zero exit and on this check; the missed-ping monitor above
  also catches a run that never happened.

Recovery-point and recovery-time are **targets until measured on the real
hosts**: RPO ≤ 26 h (24 h cadence + retry margin), RTO = the drill's measured
elapsed time plus the time to fetch the artifact and identity from their
recovery copies. The weekly drill's local timing is not a real-world RTO.

Schedule — the 04:15 IST slot belongs to a live Hermes cron job:
`13d03e073334` (`onesrm-db-backup`, `15 4 * * *`, Asia/Kolkata). It runs
`/opt/data/scripts/onesrm-db-backup-v3.sh` (the deployed copy of this v3
script) and publishes encrypted `.db.age` artifacts under
`/opt/data/backups/srm`. Read the job with `hermes cron list`, or
`$HERMES_HOME/cron/jobs.json`. Jobs run inside the Hermes container, where
`/opt/data` is the host's `/home/nabbu/.hermes` and `/usr/local/bin` is the
container's own.

Cutover — done on this host. The steps below are for a re-install or a new
host. Never install a second 04:15 writer: two writers race on `status.json`,
on retention and on the artifact set.

```bash
# 1. age on oracle and the lab; identity + recipient on the lab (above).
# 2. copy v3 beside the v1 script, so rollback stays a one-line edit
install -m 755 ops/oclab/onesrm-db-backup.sh /opt/data/scripts/onesrm-db-backup-v3.sh
# 3. repoint the live job. --script takes a filename under $HERMES_HOME/scripts/
#    and the edit is rejected until that file exists.
hermes cron edit 13d03e073334 --script onesrm-db-backup-v3.sh
# 4. force one run, then require exit 0, ok=true and a .db.age artifact
hermes cron run 13d03e073334
hermes cron runs 13d03e073334
cat /opt/data/backups/srm/status.json
/usr/local/bin/onesrm-db-backup.sh --check
# 5. missed-ping alert (optional): write the push URL; every run then pings
#    it — status=up on publish, status=down with the error otherwise
printf '%s' '<push URL>' > /opt/data/recovery/onesrm/backup-ping-url
chmod 600 /opt/data/recovery/onesrm/backup-ping-url
# 6. after the green run, apply the 14-day rule to the inherited plaintext set
#    by hand; v3 only prunes .db.age artifacts.
find /opt/data/backups/srm -maxdepth 1 -name 'srm-*.db' -mtime +14 -delete
# rollback: hermes cron edit 13d03e073334 --script onesrm-db-backup-v1.sh
```

Missed-ping alert — active on this host. The receiver is the lab Uptime Kuma
push monitor `OneSRM encrypted backup` (26 h interval, Telegram notification).
`$RECOVERY_DIR/backup-ping-url` (default `/opt/data/recovery/onesrm/backup-ping-url`)
holds the monitor URL; the job pings it from the `finish` trap, and a failed
ping never changes the exit code or `status.json`.

Legacy coexistence — the new run never touches a legacy file:

| File | Written by | Readable how | Retention |
|---|---|---|---|
| `srm-*.db` (plaintext) | pre-v2 script | SQLite directly | manual, after cutover |
| `srm-*.db.enc` (AES-CBC) | v2 script | old AES key + pre-v3 drill | v2 script, if reinstalled |
| `srm-*.db.age` (age) | v3 | identity above + v3 drill | v3, 14 days |

Rollback to the pre-v3 script leaves `.db.age` artifacts in place and ignores
them (its globs are `.db` and `.db.enc`). Keep the old AES key in the recovery
location while `.db.enc` artifacts exist.

Host-scheduler alternative — only if the backup must live outside Hermes. Pause
job `13d03e073334` first (`hermes cron pause 13d03e073334`), or the two writers
collide. `.env` is not read by cron, so pin the timezone. These lines use host
paths, not the container's:

```cron
CRON_TZ=Asia/Kolkata
15 4 * * * root RECOVERY_DIR=/home/nabbu/.hermes/recovery/onesrm /usr/local/bin/onesrm-db-backup.sh >> /var/log/onesrm-db-backup.log 2>&1
```

Post-cutover option, not a second writer at 04:15: a 16:15 run takes RPO from
24 h to 12 h. Add it only after the 04:15 cutover runs green, and guard both
lines with `flock -n`.

A local file alone never counts as remote success. The job exiting 0 says the
artifact decrypts back to the snapshot it was cut from; only the drill below
says the app can boot on it.

## onesrm-db-restore-drill (weekly, isolated)

```bash
# decrypt + verify + boot the image with --network none against a temp data dir
/usr/local/bin/onesrm-db-restore-drill.sh /opt/data/backups/srm/srm-<TS>.db.age

# artifact checks only (no docker, e.g. on a rebuild or a CI box)
/usr/local/bin/onesrm-db-restore-drill.sh <artifact> --no-boot
```

Weekly (Sunday), and again after any schema or key change. It requires a
complete manifest, fails on a ciphertext/plaintext sha or size mismatch, a
wrong identity, a bad `integrity_check`, zero users, a schema that differs from
the manifest, a users/faculty/helper row-count mismatch, or a missing
migration-21/22 table (`helper_cache`; `faculty*`). It never contacts the app
host. In the boot arm it mounts only its own mode-700 temp dir onto
`/app/data`, never a `/docker/onesrm` volume, and requires `/healthz` 200 from
inside the throwaway container. It prints `DRILL PASS`, the elapsed RTO and the
snapshot age.

`ONESRM_IMAGE` overrides the image. The default is
`ghcr.io/thenabbu/onesrm:<VERSION>` when run from a checkout (`../../VERSION`
beside the script) and `ghcr.io/thenabbu/onesrm:latest` once installed in
`/usr/local/bin`, where no checkout exists. Each run writes
`<artifact>.drill-status.json` beside the artifact (`attempt_at`, `ok`,
`duration_s`, `snapshot_age_s`, `last_success_at`, `artifact`, `error`); a
failed drill keeps the previous `last_success_at`. That file, not stdout, is
what an alert reads.
