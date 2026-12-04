# Runbook — build, deploy, rollback, restore, rotate, damp

Operator guide for a self-hosted OpenSRM. The infrastructure claims below were
re-verified live on **2026-11-22** against the oclab VPS (`ssh oracle`); re-run
the command next to a claim before trusting it after any infra change.

**The homelab is gone.** On 2026-11-19 the database, the keys and the hostname
moved to oclab; the lab container is stopped with `restart=no` and its volume is
kept for rollback only. Any `ssh lab` command in older notes returns empty and
reads as "nothing wrong".

**Read this before running any command below:** sections that still show
`ssh lab` were written for the homelab. The host is now `ssh oracle`, and the
`/data/ssd120/...` backup paths no longer exist on the production box — the
per-deploy snapshots live in `/docker/opensrm/snapshots/`. Do not run those
lines verbatim; translate the host first and re-verify the path.
Count them with `grep -c 'ssh lab' docs/runbook.md` rather than assuming this
note caught every one.

## Where things live

| Thing | Where | Verified by |
|---|---|---|
| Repo | `github.com/thenabbu/OpenSRM` — `dev` integrates, `main` is production | `git log origin/main`, `git log origin/dev` |
| Compose project | `/docker/opensrm/` on **oclab** — `docker-compose.yml` + project env file `.env` (the ONLY env file compose interpolates for this project). Six services: `opensrm`, `opensrm-dev`, prometheus, alertmanager, grafana, node | `ssh oracle 'ls -la /docker/opensrm/'` |
| Container | `opensrm`, **no published port**; Caddy at `/docker/caddy` reaches `opensrm:8080` over the external `node` network. Ingress is Cloudflare → Caddy, gated by a Cloudflare-IP allowlist and `X-Edge-Secret` | `ssh oracle 'docker port opensrm'` (prints nothing) |
| Staging container | `opensrm-dev`, same compose project and `.env`, `expose: 8080`, own volume `opensrm-dev-data`, serves `srm-dev.200871.xyz` | `ssh oracle 'docker compose -f /docker/opensrm/docker-compose.yml ps opensrm-dev'` |
| Data | named volume `opensrm_opensrm-data` → `/app/data` (`srm.db`, `fernet.key`, `opensrm.log`) | `ssh oracle 'docker inspect opensrm --format "{{range .Mounts}}{{.Name}} {{end}}"'` |
| Deploy snapshots | `/docker/opensrm/snapshots/srm.predeploy-YYYYMMDD-HHMMSS.db`, one per gated deploy | `ssh oracle 'ls -1t /docker/opensrm/snapshots \| head -3'` |
| Push tick | Hermes-host cron job `opensrm-push-tick` → `/opt/data/scripts/push-tick.sh` → `POST /internal/push/tick`; success log `/opt/data/cron/output/push-tick.log` | see [Push tick](#push-tick-scheduler-alerting-dead-man) |
| Observability stack (optional) | repo `ops/observability/` → deploy at `/docker/opensrm-obs/`; loopback-only 9092/9093, Grafana 3100 on the LAN (password-gated) | see [Observability stack](#observability-stack-optional) |
| Edge | Cloudflare (proxied, Full) → Caddy → `opensrm:8080`. **No tunnel** — the box has its own public IP, which is why Caddy carries the Cloudflare-only guard | `curl -sSI https://srm.200871.xyz/healthz \| grep -iE 'cf-ray\|strict-transport'` |
| Edge outage page | Worker `srm-maintenance` on route `srm.200871.xyz/*`, in front of the tunnel — serves the branded maintenance page when the origin is unreachable (incl. the whole host being off). Source + reproduce script: `edge/maintenance/` (`./deploy.sh`) | `curl -sI https://srm.200871.xyz/ \| grep -i x-opensrm` (`-edge: pass` up, `-maintenance: 1` down) |

Note the two env files: the host also keeps a master secret registry at
`/docker/.env`, but **compose never reads it for this project** — a `${VAR}`
that exists only there arrives empty. Every knob below goes into
`/docker/opensrm/.env`.

`OPENSRM_TAG` in that file pins production and must never be written by a
staging path. A staging deploy names `opensrm-dev` and passes `--no-deps`, or
compose reconciles the whole project and recreates prod from `OPENSRM_TAG`.

## Configuration reference

Defaults are chosen for the live instance; every one is overridable.

| Setting | Default | What it does |
|---------|---------|--------------|
| Port | 8083 | Web interface (compose maps loopback + cloudflared gateway → container 8080) |
| Rate limit (netid) | 3 per 10 min | Scrapes per account — only counted when a sync actually runs; a queued/busy/cooldown rejection is free |
| Rate limit (IP) | 10 per hour | Login attempts per IP |
| Portal budget | 30 per 10 min | Aggregate server→portal requests: full logins + preflights share 20 (preflight capped at 10), refreshes hold a reserved floor of 10, one IP holds at most 6 unauthenticated tokens |
| Sync queue wait | 45 s | How long a sync waits for a running one before returning "Sync in progress" (`SYNC_QUEUE_WAIT_S`; `0` = refuse immediately). Logins queue ahead of refreshes |
| Sync concurrency | 1 | Portal pipelines at once (`SYNC_MAX_CONCURRENCY`) |
| Portal cooldown | 5 → 30 min | After 3 consecutive portal failures: 5 min, doubling, capped at 30 |
| Session | 30 days | Cookie lifetime |
| DB lock wait | 10 s | How long a SQLite statement waits for a lock before failing |

**Environment variables:**

| Variable | Default | Purpose |
|----------|---------|---------|
| `DATA_DIR` | `/app/data` | SQLite data directory (`srm.db`, `fernet.key`, `secret`) |
| `SCOPE_FEATURES` | `hourwise,academics,fees,profile,attendance,marks` | Which SCOPE feature slugs are on; each slug maps to the operations it enables (`FEATURES` in `app/scope/ops.py`). `all` turns on everything, `off`/empty disables SCOPE entirely, an unknown slug logs a warning and is ignored |
| `FERNET_KEYS` | unset | Comma-separated encryption keys at rest — **first key encrypts, every key decrypts** (rotation without data loss). Unset → `DATA_DIR/fernet.key`. Runbook: [SECURITY.md](../SECURITY.md#key-rotation) |
| `SQLITE_JOURNAL_MODE` | `delete` | `delete` or `wal`. With `wal` a raw file copy is not a safe backup — copy the `-wal`/`-shm` sidecars too or use `sqlite3 ".backup"` |
| `LOG_LEVEL` | `INFO` | DEBUG / INFO / WARNING / ERROR |
| `SYNC_MIN_INTERVAL_S` | `300` | Refresh cache window: a refresh inside it answers from stored data — no portal contact, no quota charge (`0` disables) |
| `SYNC_QUEUE_WAIT_S` | `45` | Seconds a sync waits in queue before the busy error (`0` = refuse immediately) |
| `SYNC_MAX_CONCURRENCY` | `1` | Portal pipelines at once (read at startup) |
| `PLAYWRIGHT_FALLBACK` | unset | Unset = archived: failures return a typed portal-down error, no browser in the image. `enabled` = fall back to Playwright (needs an image built `--build-arg WITH_PLAYWRIGHT=1`) |
| `SRM_EGRESS_URL` + `SRM_PROXY_TOKEN` | unset | Route **portal** traffic through the optional Cloudflare egress worker instead of direct. SCOPE traffic is always direct |
| `TIMETABLE_EDITOR` | unset | Unset = the manual timetable editor and its save API are archived (403). `enabled` = ops fallback if the portal's published grid ever breaks |
| `PUSH_ENABLED` / `PUSH_DRY_RUN` / `PUSH_ALLOW_NETIDS` | off | Class-reminder rollout controls — [docs/push.md](push.md) |
| `PUSH_TICK_SECRET`, `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | unset | Web Push: tick-scheduler auth + VAPID keys (generated once by `scripts/generate_push_keys.py`) |
| `METRICS_SECRET` | unset | Enables `GET /internal/metrics` behind `X-Metrics-Token` for the optional observability stack ([observability stack](#observability-stack-optional)) |
| `USAGE_EVENTS_RETENTION_DAYS` | `365` | Usage-event retention, pruned automatically |
| `NTFY_ALERT_URL` | unset | ntfy topic for ERROR-level faults (5xx/unhandled), rate-limited to 1/min |
| `CHROMIUM_PATH` | auto | Chromium path for the archived Playwright fallback only |
| `TZ` | `Asia/Kolkata` | Timezone |

## Build

CI builds every green `main` push: the `tests` job (unit/docker/e2e) gates the
publish path (`.github/workflows/build.yml`, `build` needs `[meta, meta-dev]`),
which
pushes `ghcr.io/thenabbu/opensrm` as `:latest` + `:<VERSION>` (from the
`VERSION` file) — and only on the push that moved `VERSION`, so a version tag
names one immutable artifact — with OCI `version`/`revision` labels
(verified: `git show origin/main:.github/workflows/build.yml`; live labels on
the running container: `docker inspect opensrm --format
'{{json .Config.Labels}}'` → `org.opencontainers.image.version: 1.23.0`).
A red suite therefore blocks the image; there is no build step in the image
itself — the CSS is pre-compiled on the dev side and committed
(`app/static/dist/assets/app-*.css`, CI re-builds it and fails if stale), so the runtime
image carries no node/npm and no bundler.

There is **one** deploy path. `cd-production.yml` deploys the oclab VPS, which serves
production at `srm.200871.xyz`, after a green **Build & Push** on `main`. Nothing
in this repository deploys the lab. See [Deploy
(automatic)](#deploy-automatic) and [Roll back to the lab](#roll-back-to-the-lab).

## The deploy script

`scripts/deploy_gated.sh <tag-or-digest>` does the mechanical part of a deploy,
on the host that runs it. The automatic workflow runs it on the VPS. You can run
it on the lab by hand.

What it does, in order: snapshot the DB (verified — a snapshot with no users or
a failed integrity check aborts the deploy), pull the target **before** stopping
anything, pin `OPENSRM_TAG` in the project `.env`, `compose up -d`, then verify
container health + public `/healthz` + an in-container render. Any red step
re-pins the previous tag and recreates, then re-verifies the rollback.

`DEPLOY_DRY_RUN=1` rehearses the plan and changes nothing — always run that
first. Run it **on the lab**: the box is NAT'd, so a runner cannot dial in.

Two host facts this script encodes, both learned the hard way:
- the container rootfs is `read_only` and `/app/data` is not writable, so the
  snapshot goes to the `/tmp` tmpfs and is streamed out with `docker exec cat`
  (`docker cp` cannot see files on that tmpfs);
- the image reverts on rollback but the **schema does not** — which is exactly
  why the snapshot comes first.

## Deploy (automatic)

The deployment lives on the Oracle VPS and serves production at
`srm.200871.xyz`. It deploys itself, and it is the only deployment the repository
runs.

How it runs:

1. A push to `main` starts **Build & Push**.
2. If the run is green, **Deploy production (automatic)** starts. It uses the same
   commit that was built, not `main` as it is now.
3. The job asks the box what it runs. If the box already runs that version, the
   job stops. This makes a re-run safe.
4. Otherwise the job calls `deploy <version>` on the box over SSH.
5. The box fetches `scripts/deploy_gated.sh` **from the release tag**, then runs
   it: snapshot, pull, pin, `compose up -d`, verify, auto-rollback.
6. The runner then confirms two more things. The live edge is checked **on the
   box** with the wrapper's `verify` verb: `/healthz` is 200, `/login` is 200,
   and HSTS is present (proof the app still trusts the edge secret).
   Cloudflare challenges GitHub's runner egress, so a runner-side `curl` gets
   403 even when the site is healthy. That is why the edge check runs on the box.

Both deploy workflows share one concurrency group (`deploy`), because production
and staging are two services in one compose project on one host. They queue
instead of overlapping, and neither cancels the other while it runs.

The last step checks the identity of what runs, and what it can check depends on
whether this run deployed:

- **After a deploy**, the image must be the tag we asked for, and its
  `org.opencontainers.image.revision` label must equal the commit this run
  checked out. That commit is what published the tag, so a mismatch is a real
  fault and fails the run.
- **After a skip**, the image must still be the tag we asked for. The revision
  is printed and not compared. A tag is published once, from the commit that
  moved `VERSION`, so a later commit cannot change that image. Comparing the two
  failed every correct skip (run 44186834763: tag 2.12.1 built from `274efc6`,
  run at `f0dbac4`).

A failed deploy does not leave a broken site. `deploy_gated.sh` re-pins the
previous tag and verifies it before it exits non-zero.

### One-time setup

On the box, as `ubuntu`:

```bash
scp ops/oclab/opensrm-deploy.sh oracle:/tmp/opensrm-deploy
ssh oracle 'sudo install -m 755 /tmp/opensrm-deploy /usr/local/bin/opensrm-deploy'
ssh-keygen -t ed25519 -N '' -f /tmp/gha
printf 'restrict,command="/usr/local/bin/opensrm-deploy" %s\n' "$(cat /tmp/gha.pub)" \
  >> ~/.ssh/authorized_keys
```

`/usr/local/bin/opensrm-deploy` is the only program that key may run. It accepts
five verbs: `status` (deployed tag and image commit), `verify` (production edge),
`tenants` (served hostnames), `deploy <x.y.z>` and `deploy-dev <sha>`. Any other
request is refused before it reaches a shell. This matters because the box's
`docker` group is effectively root. The script is versioned at
`ops/oclab/opensrm-deploy.sh`; edit there and reinstall, never on the box.

In the repository:

```bash
gh secret   set DEPLOY_SSH_KEY --repo thenabbu/OpenSRM < /tmp/gha
gh variable set DEPLOY_HOST    --repo thenabbu/OpenSRM --body <address>
```

`DEPLOY_HOST` is a variable, not text in the workflow, because this repository is
public and the origin address is the one thing the Cloudflare-only ingress
keeps private.

### Manual deploy of the VPS

Same path, without waiting for a push:

```bash
gh workflow run cd-production.yml -f version=2.13.0
```

## Roll back to the lab

The lab no longer serves production. Its container is stopped with
`restart=no`, and its volume is kept for rollback. Move the hostname back first.
There is no workflow for it and no
`LAB_DEPLOY_SSH` secret. The `production` environment belongs to the oclab deploy.
Do this only when the lab itself needs a different
version.

The lab is behind NAT, so nothing dials in. Run the script on the host, from a
checkout on the unit you want:

```bash
ssh lab
cd /opt/data/opensrm-repo && git fetch origin --prune && git switch --detach <tag>
DEPLOY_DRY_RUN=1 bash scripts/deploy_gated.sh <tag>   # rehearse: changes nothing
bash scripts/deploy_gated.sh <tag>                    # snapshot, pull, pin, verify
```

Then check the lab's own edge by hand: `GET https://srm.200871.xyz/healthz` must
be 200, and `GET /login` must be 200 with HSTS. `scripts/post_deploy.sh` is the
lab-only helper for the rest of it: it purges the statics that changed from the
Cloudflare zone and makes sure the served bytes match `origin/main`. It knows
the lab's paths and zone, so it does not run anywhere else.

## Deploy (by hand, for reference)

**Sequence: sync the compose file FIRST, then pull.** `docker compose pull`
never touches the compose file, so every compose-level feature the repo
documents (tag pinning, `FERNET_KEYS`, `SYNC_MIN_INTERVAL_S`,
`SQLITE_JOURNAL_MODE`, the `/healthz` healthcheck, container hardening) is a
no-op until the live file matches the repo copy. On 2026-10-16 the live file
predates v1.24.0 (verified: `ssh lab 'grep -n image:
/docker/opensrm/docker-compose.yml'` → hardcoded `:latest`, no `${OPENSRM_TAG}`
— so the documented rollback below did not work until this sync).

```bash
# 0. Snapshot first whenever the release carries migrations (see Restore for
#    the drill). Recipe pinned in SECURITY.md "Key rotation" step 1 — an
#    online .backup through the container (no root needed):
ssh lab 'docker exec opensrm python -c "import sqlite3; s=sqlite3.connect(\"/app/data/srm.db\"); d=sqlite3.connect(\"/app/data/srm.predeploy.snapshot.db\"); s.backup(d); d.close(); s.close(); print(\"snapshot ok\")"'

# 1. Sync the compose file from a repo checkout (backup the old one first —
#    the .bak-<stamp> pattern already used on the lab):
ssh lab 'cp /docker/opensrm/docker-compose.yml /docker/opensrm/docker-compose.yml.bak-$(date +%Y%m%d-%H%M%S)'
scp docker-compose.yml lab:/docker/opensrm/docker-compose.yml

# 2. Make sure the knobs you expect are in the PROJECT env file:
ssh lab 'grep -c "^PUSH_ENABLED=" /docker/opensrm/.env'   # etc.

# 3. Pull + recreate + smoke:
ssh lab 'cd /docker/opensrm && docker compose pull && docker compose up -d'
bash scripts/post_deploy.sh   # from the checkout: prod-image SHA == main,
                              # edge purge + byte-identity, authenticated render
```

Post-deploy sanity (from AGENTS.md "Prod deploy + smoke"):
`GET https://srm.200871.xyz/login` → 200 with HSTS on the `cf-ray` path;
`GET /healthz` → 200 `{"status":"ok"}` (the endpoint the compose healthcheck
polls; its request lines are DEBUG at INFO level, so their absence from
`docker logs` means the log level, not a dead probe — check
`docker inspect opensrm --format '{{.State.Health.Status}}'`).

## Rollback

CI publishes `:<VERSION>` next to `:latest`, so any released version can be
pinned (verified: `git show origin/main:.github/workflows/build.yml` tag
rules; images that exist for the lab: `:1.23.0` = what ran before this
release, `:1.24.0`, `:1.25.0`). There is no `:<sha>` tag — the exact commit is
in the OCI `revision` label (`docker image inspect <img> --format
'{{index .Config.Labels "org.opencontainers.image.revision"}}'`).

```bash
ssh lab 'echo "OPENSRM_TAG=1.24.0" >> /docker/opensrm/.env'   # PROJECT env file
ssh lab 'cd /docker/opensrm && docker compose pull && docker compose up -d opensrm'
# to ride :latest again: delete the OPENSRM_TAG line, pull, up -d.
```

Prerequisite: the live compose file must carry the
`image: ghcr.io/thenabbu/opensrm:${OPENSRM_TAG:-latest}` line (repo copy does;
the lab copy did not before the first sync — see Deploy step 1). A DB rollback
is separate: if the bad release migrated the schema, pinning the old image
does not un-migrate — restore the pre-deploy snapshot instead (below), and
accept that booting the older image against a newer-schema DB is the failure
mode you are avoiding by restoring.

## Restore from a snapshot

Snapshots: nightly `sqlite3 .backup` (online, WAL-safe) of `/app/data/srm.db`,
gzipped, written by `08-app-state-pre-backup.sh` under `homelab-backup.timer`
(~03:00 IST), 7 kept in `/data/ssd120/backups/opensrm/` (verified:
`ssh lab 'systemctl status homelab-backup.timer'; ssh lab 'cat
/etc/homelab-backup/jobs.d/06-opensrm.job'; ssh lab 'ls -1t
/data/ssd120/backups/opensrm/'`). Backup failures alert on Telegram from the
backup driver itself.

### Restore drill — run it before you ever need a restore

`scripts/restore_drill.sh` proves a snapshot restores cleanly **without
touching prod**: it materialises the snapshot into a temp DB, runs
`PRAGMA integrity_check`, and prints schema version + per-table row counts
next to the live DB's (live side read-only through the container; the temp DB
is deleted on exit; nothing is written into the snapshot dir or the volume).

```bash
# on the lab host (reads only):
ssh lab 'bash -s' < scripts/restore_drill.sh              # newest snapshot
ssh lab 'bash -s' < scripts/restore_drill.sh /data/ssd120/backups/opensrm/srm.20261016.snapshot.db.gz
# verdict: FAIL on integrity error or missing table; row-count deltas vs live
# are printed as INFO (the snapshot is up to a day old — deltas are expected).
```

Drilled live 2026-10-16 (`ssh lab 'bash -s' < scripts/restore_drill.sh` →
`DRILL PASS`, RC=0): `srm.20261016.snapshot.db.gz` (03:02 IST) → integrity
`ok`, all 13 tables present, drill schema 16 vs live 17 (+1 row in
`schema_version`) — migration 17 landed after the snapshot was cut, and
the drill passes because restoring an older snapshot re-runs forward
migrations on boot; the FAIL arm is only the downgrade direction
(drill schema > live). Row deltas were the day's churn: cookies +1,
`push_sent_log` +15, `usage_events` +42, every stable table +0.

### Full prod restore (only after a drill passed)

1. `ssh lab 'docker compose stop opensrm'` (writes must stop).
2. As root, copy the drill-verified file over the volume DB:
   `ssh lab 'sudo cp <drill.db> /var/lib/docker/volumes/opensrm_opensrm-data/_data/srm.db'`
   — keep a copy of the file you are replacing (that DB is the thing you are
   restoring *from* a disaster; don't destroy the last witness).
3. `docker compose start opensrm`; the entrypoint re-chowns `/app/data`.
4. Re-verify: `GET /healthz` 200, then
   `docker exec opensrm python -c "…select max(version),count(*) from schema_version…"`
   matches the drill output.

## Key rotation

Full procedure: [SECURITY.md "Key rotation"](../SECURITY.md#key-rotation)
(generate keys in-container, `FERNET_KEYS=<new>,<old>` in
`/docker/opensrm/.env`, recreate, `scripts/rotate_fernet_key.py` dry-run →
`--apply`, drop the old key later). Two runbook-level notes:

- `FERNET_KEYS` only takes effect once the live compose file carries the
  `FERNET_KEYS=${FERNET_KEYS:-}` environment line (repo copy has it; the lab
  copy did not before the compose sync). Until then the env entry is silently
  ignored and the file key `DATA_DIR/fernet.key` stays active (verified:
  `ssh lab 'docker exec opensrm env | grep FERNET'` → empty while
  `docker exec opensrm ls -la /app/data/fernet.key` → active).
- Env is baked at container create — every key change needs
  `docker compose up -d opensrm`, not just a file edit.

## Disabling sync — no switch exists

There is **no env var or flag that disables portal sync** (verified at main:
the full env surface is
`git grep -hoE 'os\.environ\.get\("[A-Z_0-9]+' origin/main -- app/` — no
`SYNC_DISABLED`/maintenance mode; no doc claims one). When you need to damp or
stop portal contact, these are the real levers, in order of blast radius:

1. **Do nothing / wait** — the portal cooldown and the aggregate portal budget
   already damp contact automatically after failures (below).
2. **Widen the cache window** — `SYNC_MIN_INTERVAL_S` (default 300 s; inside
   the window a refresh is answered from stored data with zero portal
   requests). Requires the compose-synced env line; read per-request, so
   editing the env + `docker compose up -d opensrm` applies it.
3. **Block at the edge** — Cloudflare (tunnel/WAF) in front of :8083; the app
   never binds a LAN address, so the edge is the only door.
4. **`docker compose stop opensrm`** — takes the whole app down, not just
   sync. Students see downtime; the portal sees nothing.

A code-level sync-disable knob is out of scope here; if ops wants one, it is a
feature PR, not a runbook entry.

## Portal cooldown handling

After **3 consecutive portal failures** the app arms a global cooldown:
5 min, doubling per further failure, capped at 30 min (1800 s); one success
resets it. While armed, syncs and logins are rejected immediately with HTTP
429 `portal_cooldown` and a "Try again in N minutes" message, and a cooldown
rejection costs no per-account quota and no portal request (code:
`app/state.py` `PortalHealth` + `app/app.py` `_portal_cooldown_remaining`,
rejections at `app/app.py` login/refresh gates; `git grep -n cooldown
origin/main -- app/state.py app/app.py`).

Operator guidance:

- The log line `portal cooldown N min after M consecutive fails` is the
  alarm — it means the portal itself is failing, not OpenSRM. Check the
  portal in a browser before touching anything.
- Do **not** restart the container to "clear" it: the state is in-memory so a
  restart clears it, but you then immediately re-arm it while the portal is
  still down, and you lose the counter that tells you how bad it is. The max
  wait is 30 min by design.
- To see cooldown without grepping logs, enable `/internal/metrics`
  (below — the `opensrm_portal_cooldown_seconds` gauge).

## Observability: canary and metrics

**`scripts/canary_sync.sh <netid>`** — a manual health probe that performs
**exactly one real portal sync** against a running deployment: mints a session
cookie, `POST /api/refresh` once, asserts `ok` + non-empty attendance and
marks, deletes the cookie (trap-guaranteed), exits non-zero with the reason on
any failure. It fails loudly if the answer came from the `SYNC_MIN_INTERVAL_S`
cache window, because a canary must really touch the portal. It is **not
scheduled anywhere** — run it by hand after deploys or when users report sync
failures; fabricated netids only. (`bash scripts/canary_sync.sh` reads its own
defaults; `CANARY_BASE`/`CANARY_MINT`/`CANARY_CHECK`/`CANARY_DROP` override
each leg — that is also how its unit test runs offline.)

**`GET /internal/metrics`** — Prometheus text exposition of everything the app
measures, in eleven groups; no PII in any label (verified by
`tests/unit/test_observability_assets.py`, which asserts no netid/user/ip
label reaches any observability asset):

| Group | Series |
|---|---|
| HTTP | `opensrm_http_requests_total`, `opensrm_http_request_duration_seconds` — labelled by the matched **route rule** (`/api/marks/<netid>`, not the raw path) so a netid can never become a series |
| Sync | `opensrm_sync_total` / `_duration_seconds` (by pipeline, result, error class), `_sync_cached_total`, `_sync_joined_total`, `_parse_empty_total` (by page), `_scrape_lock_rejections_total`, `_preflight_total`, `_captcha_attempts_per_login`, `_portal_cooldown_seconds` |
| SCOPE | `opensrm_scope_calls_total`, `opensrm_scope_call_duration_seconds` — per SCOPE operation, three literal outcomes (ok / http_error / transport_error) |
| Push | `opensrm_push_send_total`, `opensrm_push_send_duration_seconds` (ok / retryable / dead / deadline / error), `opensrm_push_tick_total`, `opensrm_push_tick_last_success_timestamp_seconds` |
| Database | `opensrm_db_queries_total`, `opensrm_db_query_duration_seconds` (by leading SQL verb), `opensrm_db_size_bytes`, `opensrm_db_wal_bytes`, `opensrm_rows_{users,push_subscriptions,push_sent_log,usage_events}` |
| Users | `opensrm_events_total` (event, target, uid), `opensrm_active_users_total` (uid) — `uid` is `u` + sha256(netid)[:10], never the netid itself |
| Tabs | `opensrm_events_total{event="tab_view"}`, `opensrm_tab_render_duration_seconds` — tabs switch client-side, so this comes from a beacon (`POST /api/track/tab`), not a page load |
| Sync cost | `opensrm_sync_phase_duration_seconds` (phase=portal|scope|persist), `opensrm_sync_phase_ops_total` — one sync split by data source |
| Wait time | `opensrm_login_duration_seconds` (a cold first login), `opensrm_refresh_duration_seconds{kind}` (cache / joined / joined_timeout / synced / synced_failed) — a first login and a cache-hit refresh are different experiences, so they are never averaged together |
| SCOPE per op | `opensrm_scope_op_duration_seconds{op}`, `opensrm_scope_op_total{op,outcome}` — which SCOPE operation owns the seconds, and how each one ended |
| Product | `opensrm_users_total`, `_users_synced_total`, `_users_active_{24h,7d}`, `_users_new_{24h,7d}`, `_users_returning_24h`, `_auth_sessions_active` — read from `usage_events`/`users`/`cookies` at scrape time, so they survive a redeploy (a counter would reset to 0 and lie for the rest of the day) |
| Visits & items | `opensrm_user_session_span_seconds` (a visit is activity with no 30-min gap; closed by the next tick or by the scrape sweep), `opensrm_item_views_total{item,tab}` — from the same `POST /api/track/tab` beacon, against a closed vocabulary (`_ITEM_NAMES`) so a stale attribute cannot mint label values |
| Storage & freshness | `opensrm_user_db_bytes` (a HISTOGRAM of per-account storage, never a per-user label — a per-account size in a public dashboard is the same leak as a netid), `opensrm_last_sync_age_seconds`, `opensrm_last_usage_event_age_seconds` |
| Process | `opensrm_process_rss_bytes`, `opensrm_process_threads` |

Guarded by the `X-Metrics-Token` header matching `METRICS_SECRET`; **unset =
endpoint off** (bare 401). To enable: add `METRICS_SECRET=<value>` to
`/docker/opensrm/.env`, `docker compose up -d opensrm`, then
`curl -H "X-Metrics-Token: <value>" …/internal/metrics`. The stack below is
the only intended consumer.

Two design notes worth knowing before adding a series:

- **Cardinality is the constraint, not storage.** Every label value must come
  from a fixed vocabulary (a route rule, a SQL verb, a literal outcome class).
  A label carrying a netid, a raw path, an endpoint URL or a free-text error
  string creates one series per user and will bloat both the app's in-process
  dicts and Prometheus.
- **Gauges run at render time** (~once per 30s scrape). The DB gauges open
  their own short-lived connection rather than using `db()`, so a scrape can
  never join an in-flight transaction or block a writer.

## CAPTCHA dataset capture (off by default)

Every portal login can keep the CAPTCHA image the portal served plus the OCR
string that was submitted — a labelled dataset of REAL captchas for
retraining/evaluating the solver. Nothing about the login path changes; capture
is best-effort and can never fail a request.

**Two folders, split by the portal's own verdict:**

| Folder | Written when | Name is |
|---|---|---|
| `captcha-dataset/success/` | the login succeeded (`HRDSystem`) | the OCR text that was ACCEPTED |
| `captcha-dataset/failed/` | the portal answered `Invalid captcha` | the OCR text ddddocr returned |

Inside the container that is `/app/data/captcha-dataset/{success,failed}` — the
`opensrm-data` volume on the host.

Only those two branches are captured. A wrong **password** is NOT a captcha
failure (the captcha may well have been right), and a silent rate-limit
rejection means the portal never judged the text at all — neither writes to
`failed/`, because the label would be a lie.

- **`CAPTCHA_DATASET=1`** turns it on (read per call, so no rebuild needed).
  Unset/`0` = every entry point costs one env lookup.
- **Only inside a scrape scope.** A preflight solved while a visitor is still
  typing is discarded if they never submit — that image was never validated.
- The LAST attempt wins: each attempt restages its own image+OCR, so a rejected
  attempt lands in `failed/` and the retry that finally succeeds lands in
  `success/` under its own answer.
- Byte-identical images are deduped per folder (sha256); a cap of 100 000 files
  writes a `.full` marker instead of filling the volume.
- Each written pair appends one `captcha_seen(hash, ts, source)` row, where
  `source` is `success`/`failed` — so the solver's real accuracy is
  `success / (success + failed)` straight out of SQLite.

The OCR answer is also now filtered to the portal's own alphabet before submit
(`sanitize_captcha` in `app/captcha.py`): ddddocr was observed returning a `+`,
a character the captcha field can never contain, which is a guaranteed miss.

Manual drop-in for copies found outside the login path (another host, a
browser extension, a probe): `POST /internal/captcha` with
`{"image_b64","text","ext","folder"}` where `folder` is `success` or `failed`
(defaults to `success`), auth `X-Captcha-Token: $CAPTCHA_SECRET`
(unset = endpoint off; deliberately a DIFFERENT secret from `METRICS_SECRET`).
`GET /internal/captcha` returns `{enabled, success:{dir,count,size_bytes},
failed:{...}}`.

```bash
docker exec -e CAPTCHA_DATASET=1 opensrm printenv CAPTCHA_DATASET   # sanity
docker exec opensrm sh -c 'ls /app/data/captcha-dataset/success | head'
docker exec opensrm sh -c 'ls /app/data/captcha-dataset/success | wc -l;
                           ls /app/data/captcha-dataset/failed  | wc -l'
```

Expected rate: **one pair per cold login** (success) plus one per rejected OCR
attempt, so success accumulates slowly (a few a day) while `failed/` fills
whenever the solver misreads.


## Observability stack (optional)

`ops/observability/` in the repo is a self-contained metrics stack —
**Prometheus + Grafana + Alertmanager** — that runs NEXT TO the app
(`ops/` is in `.dockerignore`; nothing here ships inside the app image).
Design rules, all verified live on the lab daemon 2026-10-18:

- **No existing stack to extend**: the lab had no Prometheus/Grafana/Loki/
  ntfy containers (`docker ps`), and the classic ports are taken — 9090 is
  Cockpit (served its login page), 3000 is dockhand. So the stack binds
  `127.0.0.1:9092` (Prometheus) and `127.0.0.1:9093` (Alertmanager) —
  **loopback only** — and Grafana on `0.0.0.0:3100` so it opens from any
  LAN device at `http://<lab-ip>:3100` (password-gated: sign-up and
  anonymous access are off, admin is the 32-hex secret file). The
  Cloudflare tunnel is never touched — LAN exposure does not imply
  internet exposure; home NAT has no 3100 forward.
- Images pinned by tag AND digest (resolved from the registry): prometheus
  v3.13.4, alertmanager v0.34.1, grafana 13.2.4. Non-root users, `cap_drop:
  ALL`, `no-new-privileges`, `mem_limit`/`pids_limit` from a measured run
  (see the compose comments for the numbers), named volumes, retention 30d
  + 2GB size cap (the root fs had 15GiB free at design time).
- The scrape target is the app's real container-reachable bind
  `172.31.0.1:8083` (verified from a throwaway container: `wget -O-
  http://172.31.0.1:8083/healthz` → `{"status":"ok"}`); `metrics_path:
  /internal/metrics` and the `X-Metrics-Token` value comes from a mounted
  **secret file**, never inline (Prometheus `http_headers: … files:` —
  verified live: correct token scrapes `up == 1`, a deliberately-wrong
  token file makes the job go `up == 0` with the app logging its bare 401).
- Grafana: sign-up off, anonymous off, analytics + update checks off, admin
  password from a secret file, dashboard provisioned **read-only**
  (`allowUiUpdates: false` — panel edits in the UI are never saved; edit
  the JSON in the repo and restart).
- Alert delivery (verified end-to-end against a throwaway ntfy topic):
  Alertmanager's own `webhook_configs` posts to an ntfy URL carrying
  `?template=yes&title={{.commonLabels.alertname}}&message={{.commonAnnotations.summary}}`
  — ntfy's URL templating renders a proper notification, so **no bridge
  container and no Grafana-side contact point is needed**. The topic URL
  lives in a mode-600 `url_file` (the ntfy topic name is a secret by ntfy's
  design). The two rejected alternatives: a third-party alertmanager→ntfy
  bridge image (extra unpinnable-trust container) and a Grafana contact
  point (would need Grafana-managed alert rules duplicating the
  promtool-tested ones — the rules live in git, so Prometheus is the source
  of truth).

### Bring-up (exact lab steps)

The stack is a sibling compose project. One-time, on the lab host:

```bash
# 1. enable the app's metrics endpoint (project env file, NOT the master registry)
echo 'METRICS_SECRET=<long-random-value>' >> /docker/opensrm/.env
cd /docker/opensrm && docker compose up -d --force-recreate opensrm   # env is baked at create: a plain up -d leaves the old container Running with the OLD env
curl -s -o /dev/null -w '%{http_code}\n' -H 'X-Metrics-Token: <value>' \
  http://127.0.0.1:8083/internal/metrics                    # expect 200

# 2. deploy the stack (copy ops/observability/ from the repo)
mkdir -p /docker/opensrm-obs && cd /docker/opensrm-obs
#    ... copy ops/observability/* here (docker-compose.yml, prometheus/, ...)

# 3. create the secret files NEXT TO the compose file (never commit them —
#    secrets/ is gitignored). ORDER MATTERS: the files must exist AND be
#    readable by each container's uid BEFORE the first `up`, because
#    Grafana seeds the admin password into its volume on FIRST boot only.
printf '<the METRICS_SECRET value>'  > secrets/metrics_token     # no newline
printf '<grafana admin password>'    > secrets/grafana_admin
printf '<the ntfy topic URL incl. the template=... params from the compose file header>' > secrets/ntfy_url
chmod 600 secrets/*

# 4. bind mounts keep host ownership: the containers run as uid 65534
#    (prometheus/alertmanager) and 472 (grafana) and CANNOT read a 600 file
#    owned by your user. Hand the files over with a one-shot container
#    (docker group membership is all that is needed, no sudo):
docker run --rm -v "$PWD/secrets:/s" alpine:3.20 \
  sh -c 'chown 65534:65534 /s/metrics_token /s/ntfy_url; chown 472:472 /s/grafana_admin'

# 5. up
docker compose up -d
docker compose ps
```

Re-ordering gotchas burned into the steps above: if Grafana's first boot
cannot read its password file, it seeds the DB with the fallback and the
volume remembers it forever (fix = `docker compose down grafana && docker
volume rm <project>_grafana-data && up` again, in the right order).

### Access

```bash
# Grafana — primary: any LAN device
#   http://<lab-ip>:3100   (e.g. http://192.168.29.7:3100)
#   admin password: docker exec -u 472:472 opensrm-grafana \
#                     cat /run/secrets/grafana_admin
ssh -L 3100:127.0.0.1:3100 lab    # Grafana — fallback (remote/VPN), same URL
ssh -L 9092:127.0.0.1:9092 lab    # Prometheus (loopback-only)
ssh -L 9093:127.0.0.1:9093 lab    # Alertmanager (loopback-only)
```

### What each panel means

The dashboard (`opensrm-observability` uid, folder OpenSRM) is 53 panels
organised as eight collapsible subsystem **rows**. Collapse the rows you are not
looking at; a row expands only when that subsystem is in question.

**Liveness** — six stat panels, the first things to read when something is
wrong:
- **Scrape up** — `up{job="opensrm"}`: 1 = the endpoint answered. 0 = app
  down, restarting, or the token file stopped matching `METRICS_SECRET` (secret
  rotated on one side only).
- **Push tick age** — seconds since the last successful
  `POST /internal/push/tick`; the dead-man switch. Healthy ≈ 0–120s, alerts
  past 300s.
- **Portal cooldown** — live cooldown armed after 3 consecutive portal
  failures (5min doubling, capped 30min). Sustained >0 = retries keep failing.
- **Process RSS / Threads** — memory and thread count. RSS that only climbs
  across days is a leak; threads pinned at the gunicorn `--threads` ceiling
  means requests are queuing.
- **DB size** — `srm.db` on disk.

**HTTP requests**
- **Requests/min by status class** — throughput split 2xx/3xx/4xx/5xx. A 5xx
  bump is the fastest signal that a deploy broke a handler.
- **Latency p50/p95/p99 across all routes** — server-side duration.
- **Top routes by request rate** / **by p95 latency** — where the traffic and
  the slowness are. Cardinality is bounded by the route table.
- **Errors by route (5xx only)** — 4xx is excluded deliberately: bad logins and
  bot 404s would drown the signal.
- **Unmatched requests (24h)** — paths no route handles. A jump usually means a
  deploy removed a route that clients still call.

**Portal syncs**
- **Syncs/min by pipeline and outcome** — `ok` vs `error` per pipeline (http /
  playwright). Playwright is archived behind a flag, so flat zero is correct.
- **Error classes (1h)** — failing syncs by the typed `error=` label
  (bad_credentials, rate_limited, portal_cooldown, busy, portal_down,
  markup_changed, internal, auth, captcha, other).
- **Sync duration p50/p95** — buckets top at 150s = the pipeline deadline.
- **Cache hits vs joined vs real syncs** — how refreshes resolved: cached,
  joined an in-flight sync, or a real portal scrape. cached+joined should dwarf
  real syncs; if not, every user pays full scrape cost.
- **Parse-empty by page (24h)** — zero-row parses = markup drift. Alive-empty is
  legitimate for seasonal pages; a normally-populated page going empty is the
  earliest drift signal.
- **Scrape-lock rejections** — syncs refused while the lock was held.
- **Captcha attempts per login** — OCR health; creeping up = changed captcha.
- **Preflight fates** — ready / consumed / wasted / busy / failed in the
  captcha pre-warm path. High `wasted` = pre-warming sessions nobody uses.

**SCOPE backend** (second data source; failures surface as empty tabs)
- **Calls/min by operation** and **Outcome split** — ok / http_error /
  transport_error. `transport_error` = host unreachable or timed out;
  `http_error` = it answered with a fault.
- **Latency p50/p95 by operation** — client timeout is 15s; approaching it
  means imminent failures.
- **Fault rate by operation** — a single op high here points at a contract
  change on that op.

**Push notifications**
- **Delivery outcomes (1h)** — ok / retryable / dead / deadline / error.
  `dead` is a 404/410 (subscription deleted); `deadline` means the tick ran out
  of time and deferred the send.
- **Send latency p50/p95** — per-send timeout is 5s.
- **Delivery success rate** and **Push tick throughput**.

**Database**
- **Query rate by verb** — statements/min by leading SQL verb. A SELECT rate
  climbing without traffic is an N+1 or a polling loop.
- **Query latency p50/p95/p99** — reads should sit in single-digit ms; rising
  write p95 means lock contention.
- **DB and WAL size** — a WAL that only grows means checkpoints are not
  completing.
- **Row counts** — users = adoption; push_subscriptions growing without users =
  dead devices; push_sent_log / usage_events are retention-managed, so growth
  there means pruning broke.

### What each alert means (thresholds are STARTING POINTS)

Every threshold was picked at design time with no production history —
**retune from real data after a few weeks**; each rule's comment in
`ops/observability/prometheus/rules/opensrm.yml` says what firing means:

| Alert | Fires when | First action |
|---|---|---|
| OpenSRMAppDown | scrape down 5m | `docker ps` + `docker logs opensrm` |
| OpenSRMPushTickStale | no tick >5m, 5m sustained | `ssh oracle`, then check `/etc/cron.d/opensrm-push-tick` and `/var/log/opensrm-push-tick.log` |
| OpenSRMSyncFailureRatioHigh | >20% failing, ≥10 syncs/h | read the error= breakdown |
| OpenSRMParseEmpty | any parse-empty in 1h | compare a capture vs `app/portal/parsers/` |
| OpenSRMSyncP95TooSlow | p95 >90s for 1h | correlate lock rejections |
| OpenSRMScrapeLockRejectionsBurst | >10 in 15m, 5m sustained | check p95 + app logs |
| OpenSRMPortalCooldownActive | cooldown >0 for 10m | portal health / cooldown section above |
| OpenSRMHttp5xxRatioHigh | >5% of requests 5xx, ≥20 requests, 15m | Errors-by-route panel, then `docker logs opensrm` for the traceback |
| OpenSRMRouteLatencyDegraded | a non-sync route p95 >5s for 30m | that route's handler: slow query, lock contention or upstream timeout |
| OpenSRMWalGrowing | WAL >256MiB for 1h | a long-lived reader is blocking checkpoints — look for a stuck sync |
| OpenSRMRetentionNotPruning | push_sent_log or usage_events >500k rows for 2h | the push tick's retention step is failing or the prune throws |

The rule unit tests (`opensrm.test.yml`, run by the CI promtool step) prove
each rule BOTH fires on crafted bad series and stays quiet on the matching
good one.

### Tuning

- Edit `ops/observability/prometheus/rules/opensrm.yml` in a PR — the running
  stack picks changes up only via `docker compose up -d --force-recreate` (the
  lifecycle/reload endpoint is deliberately OFF:
  `--no-web.enable-lifecycle`).
- **Never hand-edit the dashboard JSON.** It is generated: change
  `scripts/build_dashboard.py`, run it, commit both. Panel ids, grid positions
  and refIds are derived there, so hand edits get silently reverted on the next
  build. `python3 scripts/build_dashboard.py --check` exits non-zero when the
  committed JSON is stale (CI runs it).
- Grafana UI panel edits are never saved (read-only provisioning).
- Retention: `--storage.tsdb.retention.time=30d` + `.size=2GB` in the
  compose file.

### Restore / teardown

The stack holds NO authoritative data — deleting everything loses only
metrics history: `docker compose down -v` removes the three named volumes;
`ops/observability/` + the secrets files in `/docker/opensrm-obs/` recreate
it. The app runs with or without it (endpoint returns 401 to nothing).

## Push tick (scheduler, alerting, dead-man)

**Scheduler: plain cron on oclab, the box that runs production.**
`/etc/cron.d/opensrm-push-tick` runs `/usr/local/bin/opensrm-push-tick.sh`
every minute as root. The script reads `PUSH_TICK_SECRET` from
`/docker/opensrm/.env`, POSTs `https://srm.200871.xyz/internal/push/tick`
with `X-Push-Tick` and a 25 s client timeout, and appends one line per
attempt to `/var/log/opensrm-push-tick.log`. Both files are copied from
`ops/oclab/` in this repo.

Verified 2026-11-27: ticks at 07:46, 07:47, 07:48, 07:49 and 07:50 IST, each
`200` with `{"ok": true, "mode": "live"}`. The Prometheus gauge
`opensrm_push_tick_last_success_timestamp_seconds` appeared in the same
window, so the dead-man rule below has a series to watch.

The two earlier schedulers are gone from the live path:

- Hermes cron `opensrm-push-tick`, id `4352c6d4be31` — **removed**
  2026-11-27, with its script `/opt/data/scripts/push-tick.sh` and its log.
  Nothing on the Hermes host drives the tick now.
- cron-job.org `opensrm-push-tick`, id `8744871` — **disabled** (last run
  2026-11-04 09:50 IST). It stays as the fallback for a broken oclab host.

The script is silent in the cron-mail sense (its output goes to `/dev/null`)
and it keeps no failure counter. It does not need one: the app's own gauge
plus the Prometheus rule are the alert path, and they sit outside the process
that fails. Failures still reach ntfy through two independent chains:

1. **Stale-tick chain** — `OpenSRMPushTickStale` fires when the gauge is
   more than 300 s old for 5 m, and Alertmanager delivers it to ntfy.
2. **App chain** — `NTFY_ALERT_URL` in the project env file makes the app
   POST its own ERROR-level (5xx/unhandled, **not** WARNING) log records to
   ntfy, rate-limited 1/min (`app/logging_setup.py` `NtfyHandler`).

### Dead-man (implemented — Prometheus alert on the app's own gauge)

Both alert chains used to be generated **inside the Hermes host**: if that
host (or the cron job) died or the job got disabled, ticks stopped and
**nothing alerted** — no monitor watched a missing tick anywhere (verified
at design time: the job's `monitor_url`/`monitor_script` were null in
`jobs.json`; Uptime Kuma had 29 monitors, zero matching
OpenSRM/push/cron/heartbeat; Kuma's `hermes Docker` monitor only saw the
container being down, not a stopped job). A missing tick was also silent for
up to ~2 min by design (the 3-failure rule).

**Implemented fix — the app itself is now the heartbeat (v1.25.x):** every
successful `POST /internal/push/tick` increments
`opensrm_push_tick_total{outcome="ok"|"error"}` and stamps the
`opensrm_push_tick_last_success_timestamp_seconds` gauge (same `app/metrics.py`
module, no PII in labels; auth-failed ticks deliberately move nothing — an
outside prober must not be able to fake scheduler liveness). The
observability stack's `OpenSRMPushTickStale` rule fires when the stamp goes
>5 min stale for 5m sustained, and Alertmanager delivers it to ntfy — so the
alarm lives OUTSIDE the process that fails, which was the whole point.
Both the counter and the gauge are pinned by `tests/unit/test_push_tick.py`
(27/27) and the rule is promtool-tested both ways.

Live on oclab since 2026-11-27. The observability stack runs there, and a
direct query of `opensrm_push_tick_last_success_timestamp_seconds` through
the Prometheus container returned a fresh series, so the dead-man watches a
real value rather than nothing. A stack-free alternative — an Uptime Kuma
push monitor fed by the tick script — stays valid but is not needed.

## Upgrade notes (accumulated)

- **Observability stack (2026-10-18)** — first bring-up on the lab follows
  the exact steps in [Observability stack](#observability-stack-optional):
  set `METRICS_SECRET` in `/docker/opensrm/.env` and `docker compose up -d
  --force-recreate opensrm` (the compose file passes the key through its
  `environment:` list — without that line a .env key is never injected; and
  a plain `up -d` does not recreate, so the env stays old), copy `ops/observability/` to `/docker/opensrm-obs/`,
  create the three 600-mode secret files there (`metrics_token` =
  the METRICS_SECRET value, `grafana_admin`, `ntfy_url` with the template
  params — exact strings in the compose file header), hand them to the
  container uids with the one-shot `docker run … chown` line, then
  `docker compose up -d`. ORDER MATTERS: Grafana seeds its admin password
  from the secret file on first boot only.
- **Snapshot before any release that carries migrations** — pinned recipe in
  Deploy step 0; ad-hoc pre-deploy snapshots on the lab have inconsistent
  names (`srm.db.predeploy-<unixts>`, `srm.db.bak-pre-<ver>-<stamp>`) and no
  generating script — use the pinned recipe so the drill covers what you made.
- **Dead env cleanup** — `OPENROUTER_API_KEY` was removed from the repo (A5;
  `git grep -n OPENROUTER origin/main` → no matches) but the lab still carries
  it in the project env and the pre-sync compose: delete the line from both
  during the first compose sync.
- **`FERNET_KEYS` stays inert** until the compose sync lands the env line
  (Key rotation above).
