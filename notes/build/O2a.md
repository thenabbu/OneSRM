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

- [ ] scripts written, `bash -n` clean
- [ ] `--selftest` green
- [ ] asset suite green (>=22 checks)
- [ ] `gates.sh --fast` green
- [ ] PR open against dev
