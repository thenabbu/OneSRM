# O2a — encrypted off-host backup + isolated restore drill

Attempt 1. Branch `feat/obs-backup-recovery`.

## Baseline measured before any change

- Worktree clean at `fa72dea1` (the card's expected base). `origin/dev` had
  moved to `9dfa73e6` (PR #408 merged while this card sat queued), so the
  branch was fast-forwarded with `git merge --ff-only origin/dev` before any
  edit. Real base for this PR: **9dfa73e6**.
- The working backup lives outside the repo: `/opt/data/scripts/onesrm-db-backup.sh`
  (20 lines). It ssh's to oracle, runs the sqlite3 online-backup API inside
  `onesrm`, streams the **plaintext** DB to `/opt/data/backups/srm/srm-<TS>.db`,
  checks integrity + users>0 locally, prunes at `-mtime +14`, and publishes with
  `mv`. No encryption, no manifest, no status file, no post-transfer verify, no
  drill, no key handling.
- Destination `/opt/data/backups/srm` holds 5 plaintext DBs (1.7–3.7 MB,
  2026-12-09..13). It is on the lab host, i.e. off the OneSRM VPS. Destination
  kept as-is.
- This host has **no `sqlite3` CLI and no `jq`**; it has python3 3.14.9 and
  openssl 3.5.7. All parsing is python3.
- No `onesrm` image exists locally, so the drill's container arm cannot run
  here. It is coded behind `--no-boot` for the artifact arm and reported as
  unproved in the evidence file.
- App facts the scripts must match: DB `/app/data/srm.db`; `/healthz` is a DB
  ping (`app/observability.py:39`); CMD is gunicorn on `0.0.0.0:8080`;
  `entrypoint.sh` chowns `/app/data` then `setpriv` to uid 10001; newest
  migrations are 21 (`helper_cache`) and 22 (`faculty*`).

## Build log

- [x] scripts written, `bash -n` clean
- [x] `--selftest` green (schema 22 fixture, manifest printed, decrypt = integrity ok / 1 user)
- [x] asset suite green: 23/23 (5 new checks, 9.5s)
- [x] `gates.sh --fast` green (web includes 441 vitest tests; the host is slow, ~7 min)
- [x] PR open against dev: #409, 19/19 checks pass at 776832de

## Two bugs the selftest caught (kept here, not in the script)

- `TS` was used before it was set (`set -u` exit) and the ERR trap does not
  fire on an unbound-variable exit, so status.json said `ok:false, error:null`.
  Fix: set TS up front, and the exit trap fills `error` from the exit code when
  the ERR trap did not.
- The drill printed `drill: PASS`, the suite asserted `DRILL PASS`. The script
  now prints the verdict string the docs promise.

## Unproved (see evidence/O2a/776832de/result.json `remaining`)

Real ssh/docker transport and the real key; the drill's `/healthz` boot arm
(no onesrm image on this host); the cron cutover (out of scope).

## Fix pass — reviewer findings F1-F10

Code at `41f878a3`; fixes stay inside the two scripts, `ops/oclab/README.md`,
`docs/runbook.md` and the asset suite. Every proof below is a command that ran in
this worktree with fabricated fixtures (throwaway keys in `mktemp` dirs, no real
key, no VPS command).

- **F1** — `finish()` now disarms the trap (`trap - ERR`) before its cleanup ssh.
  Proof: `BACKUP_DEST=<tmp> BACKUP_KEY_FILE=<tmp>/absent.key ONESRM_REMOTE=127.0.0.1
  bash ops/oclab/onesrm-db-backup.sh` exits 1 and `status.json` carries
  `"error": "key file … missing — openssl rand -hex 32 > …"`, not
  `line 78: exit 1 failed`. Mutation check: deleting the line reproduces
  `line 80: exit 1 failed` and the new suite check goes red.
- **F2** — `guard_key` requires `^[0-9a-f]{64}$` after stripping the newline;
  `status.json` carries `key_id`; a `key_id` that differs from the newest
  manifest stops the run unless `ALLOW_KEY_ROTATION=1`. Proof: a mode-600 file
  of 64 non-hex bytes → exit 1, "not exactly 64 hex characters"; a different
  valid key → exit 1, "key_id changed …"; `ALLOW_KEY_ROTATION=1` → exit 0 and
  `status.json key_id` equals `sha256sum(key)`.
- **F3** — `finish()` removes `$ART.part` on every path. Proof: a stub `openssl`
  that fails at `enc` → exit 1 and the destination holds `status.json` only.
  Mutation check: with the removal deleted the 0-byte `.part` survives and the
  new check goes red.
- **F4** — the runbook now states the truth: the online-backup snapshot lands in
  the container's `/tmp` and the exit trap deletes it on every path; plaintext
  crosses ssh and is encrypted on the lab side; encrypting at the source is a
  separate design change. The old "no plaintext on the VPS" sentence is gone and
  the suite fails if it comes back.
- **F5** — `status.json` gains `last_success_at`, read from the newest manifest
  before the write, so a failed run does not erase the last success. The drill
  writes `<artifact>.drill-status.json` with exactly `attempt_at`, `ok`,
  `last_success_at`, `error`. Proof: a passing drill records itself as the last
  success; a tampered artifact records `ok:false` with the cause and no success.
- **F6** — the drill reads `iter` from the manifest (200000 only when absent).
  Proof: manifest `iter` forced to 100000 → `bad decrypt`, exit 1; hardcoding
  200000 makes that check red.
- **F7** — `finish()` writes the status file before `rm -rf "$WORK"`, so a
  default `--selftest` leaves no temp dest: `ls -d /tmp/onesrm-backup.*` reports
  0 before and 0 after.
- **F8** — every ssh call uses `-o BatchMode=yes -o ConnectTimeout=10`
  (backup: cleanup, snapshot stream, `docker exec python3`, `docker inspect`).
- **F9** — the drill's image default is documented for both paths and the code
  carries the comment: `VERSION` from a checkout, `:latest` once installed in
  `/usr/local/bin` where no `../../VERSION` exists. `ONESRM_IMAGE` overrides.
- **F10** — host state checked read-only on this lab host: `/etc/cron.d` holds
  only `dockhand-scanner-volumes` and `e2scrub_all`; root's crontab has only
  `run-parts` lines; `nabbu`'s crontab has no onesrm line; no onesrm systemd
  unit or timer. `homelab-backup.timer` IS enabled (03:00 daily) but
  `/usr/local/bin/homelab-backup.sh` contains no `onesrm` reference, and
  `/data/ssd120/backups/onesrm/` does not exist (only `.../opensrm/` with old
  logs and a Fernet key). **Correction (fix2):** that pass read only `/etc/cron.d`,
  `/etc/crontab`, the spool crontabs and systemd timers, so it missed the Hermes
  cron store. Job `13d03e073334` (`onesrm-db-backup`, `15 4 * * *`,
  Asia/Kolkata) has run `/opt/data/scripts/onesrm-db-backup.sh` daily at 04:15
  IST, so the 04:15 slot is the existing one and the cutover repoints that job
  instead of adding a slot. The runbook and the README now name that job and
  give `hermes cron list` as the check.

Suite: 27/27 passed (`tests/unit/test_observability_assets.py`, 4 new checks).
Each new check was made red by reintroducing its fault (F1, F2, F3, F6) and green
again on restore. `VENV=<wt>/.venv bash scripts/gates.sh --fast` → exit 0,
`GATES GREEN`.

## F10 (fix2) — the live scheduler, and the cutover that repoints it

The first F10 pass checked `/etc/cron.d`, `/etc/crontab`, the spool crontabs and
the systemd timers, found no timer, and wrote that the backup was unscheduled.
That was wrong: it never read the Hermes cron store (`$HERMES_HOME/cron/jobs.json`).

What this host shows (`hermes cron list`, inside the Hermes container):

```
13d03e073334 [active]
    Name:      onesrm-db-backup
    Schedule:  15 4 * * *
    Script:    onesrm-db-backup.sh
    Timezone:  Asia/Kolkata
    Last run:  2026-12-14T04:15:24+05:30  ok
```

The job has run daily at 04:15 IST since 2026-12-10 and left six plaintext
`srm-*.db` files in `/opt/data/backups/srm`. `/opt/data/keys` does not exist at
fix2 time, so the v2 script cannot run until the key step is done.

Docs corrected: `docs/runbook.md` (both schedule sentences) and
`ops/oclab/README.md` (the Schedule section) now name job `13d03e073334`, give
`hermes cron list` as the read-only check, and make the cutover a repoint of
that job (`hermes cron edit 13d03e073334 --script onesrm-db-backup-v2.sh`).
The 16:15 run is labelled a post-cutover option, not a second 04:15 writer.

`tests/unit/test_observability_assets.py` check 18 now pins the true state: the
runbook must name `13d03e073334` and `hermes cron list`, and must not claim the
backup is unscheduled or the slot merely proposed. The old pin asserted the
opposite (`"the existing slot" not in text`), which is how the false claim passed.

No script logic touched. `bash -n` on both scripts, the asset suite and
`gates.sh --fast` are the bar.
