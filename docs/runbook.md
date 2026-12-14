# Runbook — build, deploy, rollback, restore, rotate, damp

Operator guide for a self-hosted OneSRM. The infrastructure claims below were
re-verified live on **2026-11-22** against the oclab VPS (`ssh oracle`); re-run
the command next to a claim before trusting it after any infra change.

**The homelab is gone.** On 2026-11-19 the database, the keys and the hostname
moved to oclab; the lab container is stopped with `restart=no` and its volume is
kept for rollback only. Any `ssh lab` command in older notes returns empty and
reads as "nothing wrong".

**Read this before running any command below:** sections that still show
`ssh lab` were written for the homelab. The host is now `ssh oracle`, and the
`/data/ssd120/...` backup paths no longer exist on the production box — the
per-deploy snapshots live in `/docker/onesrm/snapshots/`. Do not run those
lines verbatim; translate the host first and re-verify the path.
Count them with `grep -c 'ssh lab' docs/runbook.md` rather than assuming this
note caught every one.

## Where things live

| Thing | Where | Verified by |
|---|---|---|
| Repo | `github.com/thenabbu/OneSRM` — `dev` integrates, `main` is production | `git log origin/main`, `git log origin/dev` |
| Compose project | `/docker/onesrm/` on **oclab** — `docker-compose.yml` + project env file `.env` (the ONLY env file compose interpolates for this project). Five services: `onesrm`, `onesrm-dev`, `onesrm-prometheus`, `onesrm-alertmanager`, `onesrm-grafana` (`node` is an external network shared with Caddy, not a service) | `ssh oracle 'docker compose -f /docker/onesrm/docker-compose.yml ps'` |
| Container | `onesrm`, **no published port**; Caddy at `/docker/caddy` reaches `onesrm:8080` over the external `node` network. Ingress is Cloudflare → Caddy, gated by a Cloudflare-IP allowlist and `X-Edge-Secret` | `ssh oracle 'docker port onesrm'` (prints nothing) |
| Staging container | `onesrm-dev`, same compose project and `.env`, `expose: 8080`, own volume `opensrm_onesrm-dev-data` (Docker prefixes the volume with the compose project name, which is `opensrm`), serves `srm-dev.200871.xyz` | `ssh oracle 'docker compose -f /docker/onesrm/docker-compose.yml ps onesrm-dev'` |
| Data | named volume `opensrm_onesrm-data` → `/app/data` (`srm.db`, `fernet.key`, `onesrm.log`) | `ssh oracle 'docker inspect onesrm --format "{{range .Mounts}}{{.Name}} {{end}}"'` |
| Deploy snapshots | `/docker/onesrm/snapshots/srm.predeploy-YYYYMMDD-HHMMSS.db`, one per gated deploy | `ssh oracle 'ls -1t /docker/onesrm/snapshots \| head -3'` |
| Push tick | oclab cron `/etc/cron.d/onesrm-push-tick` → `/usr/local/bin/onesrm-push-tick.sh` → `POST /internal/push/tick`; success log `/var/log/onesrm-push-tick.log` | see [Push tick](#push-tick-scheduler-alerting-dead-man) |
| Observability stack (optional) | repo `ops/observability/` → config under `/docker/onesrm/obs/`, services in the main compose project; Prometheus and Alertmanager publish **no host port**, Grafana binds `127.0.0.1:3100` (password-gated) | see [Observability stack](#observability-stack-optional) |
| Edge | Cloudflare (proxied, Full) → Caddy → `onesrm:8080`. **No tunnel** — the box has its own public IP, which is why Caddy carries the Cloudflare-only guard | `curl -sSI https://srm.200871.xyz/healthz \| grep -iE 'cf-ray\|strict-transport'` |

Note the two env files: the host also keeps a master secret registry at
`/docker/.env`, but **compose never reads it for this project** — a `${VAR}`
that exists only there arrives empty. Every knob below goes into
`/docker/onesrm/.env`.

`ONESRM_TAG` in that file pins production and must never be written by a
staging path. A staging deploy names `onesrm-dev` and passes `--no-deps`, or
compose reconciles the whole project and recreates prod from `ONESRM_TAG`.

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
| `SCOPE_FEATURES` | `hourwise,academics,fees,profile,attendance,marks,timetable` | Which SCOPE feature slugs are on; each slug maps to the operations it enables (`FEATURES` in `app/scope/ops.py`). `all` turns on everything, `off`/empty disables SCOPE entirely, an unknown slug logs a warning and is ignored |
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
pushes `ghcr.io/thenabbu/onesrm` as `:latest` + `:<VERSION>` (from the
`VERSION` file) — and only on the push that moved `VERSION`, so a version tag
names one immutable artifact — with OCI `version`/`revision` labels
(verified: `git show origin/main:.github/workflows/build.yml`; live labels on
the running container: `docker inspect onesrm --format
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
anything, pin `ONESRM_TAG` in the project `.env`, `compose up -d`, then verify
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
scp ops/oclab/onesrm-deploy.sh oracle:/tmp/onesrm-deploy
ssh oracle 'sudo install -m 755 /tmp/onesrm-deploy /usr/local/bin/onesrm-deploy'
ssh-keygen -t ed25519 -N '' -f /tmp/gha
printf 'restrict,command="/usr/local/bin/onesrm-deploy" %s\n' "$(cat /tmp/gha.pub)" \
  >> ~/.ssh/authorized_keys
```

`/usr/local/bin/onesrm-deploy` is the only program that key may run. It accepts
five verbs: `status` (deployed tag and image commit), `verify` (production edge),
`tenants` (served hostnames), `deploy <x.y.z>` and `deploy-dev <sha>`. Any other
request is refused before it reaches a shell. This matters because the box's
`docker` group is effectively root. The script is versioned at
`ops/oclab/onesrm-deploy.sh`; edit there and reinstall, never on the box.

In the repository:

```bash
gh secret   set DEPLOY_SSH_KEY --repo thenabbu/OneSRM < /tmp/gha
gh variable set DEPLOY_HOST    --repo thenabbu/OneSRM --body <address>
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
no-op until the live file matches the repo copy. On 2026-10-16 the then-live
file predated v1.24.0 (hardcoded `:latest`, no `${ONESRM_TAG}` — so the
documented rollback below did not work until this sync).

```bash
# 0. Snapshot first whenever the release carries migrations (see Restore for
#    the drill). Recipe pinned in SECURITY.md "Key rotation" step 1 — an
#    online .backup through the container (no root needed):
ssh oracle 'docker exec onesrm python -c "import sqlite3; s=sqlite3.connect(\"/app/data/srm.db\"); d=sqlite3.connect(\"/app/data/srm.predeploy.snapshot.db\"); s.backup(d); d.close(); s.close(); print(\"snapshot ok\")"'

# 1. Sync the compose file from a repo checkout (backup the old one first —
#    the .bak-<stamp> pattern already used on the box):
ssh oracle 'cp /docker/onesrm/docker-compose.yml /docker/onesrm/docker-compose.yml.bak-$(date +%Y%m%d-%H%M%S)'
scp docker-compose.yml oracle:/docker/onesrm/docker-compose.yml

# 2. Make sure the knobs you expect are in the PROJECT env file:
ssh oracle 'grep -c "^PUSH_ENABLED=" /docker/onesrm/.env'   # etc.

# 3. Pull + recreate + smoke:
ssh oracle 'cd /docker/onesrm && docker compose pull && docker compose up -d'
bash scripts/post_deploy.sh   # from the checkout: prod-image SHA == main,
                              # edge purge + byte-identity, authenticated render
```

Post-deploy sanity (from AGENTS.md "Prod deploy + smoke"):
`GET https://srm.200871.xyz/login` → 200 with HSTS on the `cf-ray` path;
`GET /healthz` → 200 `{"status":"ok"}` (the endpoint the compose healthcheck
polls; its request lines are DEBUG at INFO level, so their absence from
`docker logs` means the log level, not a dead probe — check
`docker inspect onesrm --format '{{.State.Health.Status}}'`).

## Rollback

CI publishes `:<VERSION>` next to `:latest`, so any released version can be
pinned (verified: `git show origin/main:.github/workflows/build.yml` tag
rules; images that exist for the lab: `:1.23.0` = what ran before this
release, `:1.24.0`, `:1.25.0`). There is no `:<sha>` tag — the exact commit is
in the OCI `revision` label (`docker image inspect <img> --format
'{{index .Config.Labels "org.opencontainers.image.revision"}}'`).

```bash
ssh oracle 'echo "ONESRM_TAG=1.24.0" >> /docker/onesrm/.env'   # PROJECT env file
ssh oracle 'cd /docker/onesrm && docker compose pull && docker compose up -d onesrm'
# to ride :latest again: delete the ONESRM_TAG line, pull, up -d.
```

Prerequisite: the live compose file must carry the
`image: ghcr.io/thenabbu/onesrm:${ONESRM_TAG:-latest}` line (repo copy does;
the lab copy did not before the first sync — see Deploy step 1). A DB rollback
is separate: if the bad release migrated the schema, pinning the old image
does not un-migrate — restore the pre-deploy snapshot instead (below), and
accept that booting the older image against a newer-schema DB is the failure
mode you are avoiding by restoring.

## Restore from a snapshot

Snapshots are written by `scripts/deploy_gated.sh` before every gated deploy:
`srm.predeploy-YYYYMMDD-HHMMSS.db` in `/docker/onesrm/snapshots/` (plain, not
gzipped; the script refuses to deploy if the snapshot has no users). There is
no nightly backup job on oclab: the old `sqlite3 .backup` job under
`homelab-backup.timer` (7 kept in `/data/ssd120/backups/onesrm/`) died with the
lab on 2026-11-19.

### Restore drill — run it before you ever need a restore

`scripts/restore_drill.sh` proves a snapshot restores cleanly **without
touching prod**: it materialises the snapshot into a temp DB, runs
`PRAGMA integrity_check`, and prints schema version + per-table row counts
next to the live DB's (live side read-only through the container; the temp DB
is deleted on exit; nothing is written into the snapshot dir or the volume).

```bash
# on the box (reads only). The drill expects a gzipped snapshot:
ssh oracle 'gzip -c /docker/onesrm/snapshots/srm.predeploy-YYYYMMDD-HHMMSS.db > /tmp/srm.snapshot.db.gz;
            bash -s /tmp/srm.snapshot.db.gz' < scripts/restore_drill.sh
# verdict: FAIL on integrity error or missing table; row-count deltas vs live
# are printed as INFO (the snapshot predates the last deploy — deltas are expected).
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

1. `ssh oracle 'cd /docker/onesrm && docker compose stop onesrm'` (writes must stop).
2. As root, copy the drill-verified file over the volume DB:
   `ssh oracle 'sudo cp <drill.db> /var/lib/docker/volumes/opensrm_onesrm-data/_data/srm.db'`
   — keep a copy of the file you are replacing (that DB is the thing you are
   restoring *from* a disaster; don't destroy the last witness).
3. `ssh oracle 'cd /docker/onesrm && docker compose start onesrm'`; the entrypoint re-chowns `/app/data`.
4. Re-verify: `GET /healthz` 200, then
   `docker exec onesrm python -c "…select max(version),count(*) from schema_version…"`
   matches the drill output.

## Key rotation

Full procedure: [SECURITY.md "Key rotation"](../SECURITY.md#key-rotation)
(generate keys in-container, `FERNET_KEYS=<new>,<old>` in
`/docker/onesrm/.env`, recreate, `scripts/rotate_fernet_key.py` dry-run →
`--apply`, drop the old key later). Two runbook-level notes:

- `FERNET_KEYS` only takes effect once the live compose file carries the
  `FERNET_KEYS=${FERNET_KEYS:-}` environment line (repo copy has it; the lab
  copy did not before the compose sync). Until then the env entry is silently
  ignored and the file key `DATA_DIR/fernet.key` stays active (verified:
  `ssh oracle 'docker exec onesrm env | grep FERNET'` → empty while
  `docker exec onesrm ls -la /app/data/fernet.key` → active).
- Env is baked at container create — every key change needs
  `docker compose up -d onesrm`, not just a file edit.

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
   editing the env + `docker compose up -d onesrm` applies it.
3. **Block at the edge** — Cloudflare (tunnel/WAF) in front of :8083; the app
   never binds a LAN address, so the edge is the only door.
4. **`docker compose stop onesrm`** — takes the whole app down, not just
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
  alarm — it means the portal itself is failing, not OneSRM. Check the
  portal in a browser before touching anything.
- Do **not** restart the container to "clear" it: the state is in-memory so a
  restart clears it, but you then immediately re-arm it while the portal is
  still down, and you lose the counter that tells you how bad it is. The max
  wait is 30 min by design.
- To see cooldown without grepping logs, enable `/internal/metrics`
  (below — the `onesrm_portal_cooldown_seconds` gauge).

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
| HTTP | `onesrm_http_requests_total`, `onesrm_http_request_duration_seconds` — labelled by the matched **route rule** (`/api/marks/<netid>`, not the raw path) so a netid can never become a series |
| Sync | `onesrm_sync_total` / `_duration_seconds` (by pipeline, result, error class), `_sync_cached_total`, `_sync_joined_total`, `_parse_empty_total` (by page), `_scrape_lock_rejections_total`, `_preflight_total`, `_captcha_attempts_per_login`, `_portal_cooldown_seconds` |
| SCOPE | `onesrm_scope_calls_total`, `onesrm_scope_call_duration_seconds` — per SCOPE operation, three literal outcomes (ok / http_error / transport_error) |
| Push | `onesrm_push_send_total`, `onesrm_push_send_duration_seconds` (ok / retryable / dead / deadline / error), `onesrm_push_tick_total`, `onesrm_push_tick_last_success_timestamp_seconds` |
| Database | `onesrm_db_queries_total`, `onesrm_db_query_duration_seconds` (by leading SQL verb), `onesrm_db_size_bytes`, `onesrm_db_wal_bytes`, `onesrm_rows_{users,push_subscriptions,push_sent_log,usage_events}` |
| Users | `onesrm_events_total` (event, target, uid), `onesrm_active_users_total` (uid) — `uid` is `u` + sha256(netid)[:10], never the netid itself |
| Tabs | `onesrm_events_total{event="tab_view"}`, `onesrm_tab_render_duration_seconds` — tabs switch client-side, so this comes from a beacon (`POST /api/track/tab`), not a page load |
| Sync cost | `onesrm_sync_phase_duration_seconds` (phase=portal|scope|persist), `onesrm_sync_phase_ops_total` — one sync split by data source |
| Wait time | `onesrm_login_duration_seconds` (a cold first login), `onesrm_refresh_duration_seconds{kind}` (cache / joined / joined_timeout / synced / synced_failed) — a first login and a cache-hit refresh are different experiences, so they are never averaged together |
| SCOPE per op | `onesrm_scope_op_duration_seconds{op}`, `onesrm_scope_op_total{op,outcome}` — which SCOPE operation owns the seconds, and how each one ended |
| Product | `onesrm_users_total`, `_users_synced_total`, `_users_active_{24h,7d}`, `_users_new_{24h,7d}`, `_users_returning_24h`, `_auth_sessions_active` — read from `usage_events`/`users`/`cookies` at scrape time, so they survive a redeploy (a counter would reset to 0 and lie for the rest of the day) |
| Visits & items | `onesrm_user_session_span_seconds` (a visit is activity with no 30-min gap; closed by the next tick or by the scrape sweep), `onesrm_item_views_total{item,tab}` — from the same `POST /api/track/tab` beacon, against a closed vocabulary (`_ITEM_NAMES`) so a stale attribute cannot mint label values |
| Storage & freshness | `onesrm_user_db_bytes` (a HISTOGRAM of per-account storage, never a per-user label — a per-account size in a public dashboard is the same leak as a netid), `onesrm_last_sync_age_seconds`, `onesrm_last_usage_event_age_seconds` |
| Process | `onesrm_process_rss_bytes`, `onesrm_process_threads` |

Guarded by the `X-Metrics-Token` header matching `METRICS_SECRET`; **unset =
endpoint off** (bare 401). To enable: add `METRICS_SECRET=<value>` to
`/docker/onesrm/.env`, `docker compose up -d onesrm`, then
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
`onesrm-data` volume on the host.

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
docker exec -e CAPTCHA_DATASET=1 onesrm printenv CAPTCHA_DATASET   # sanity
docker exec onesrm sh -c 'ls /app/data/captcha-dataset/success | head'
docker exec onesrm sh -c 'ls /app/data/captcha-dataset/success | wc -l;
                           ls /app/data/captcha-dataset/failed  | wc -l'
```

Expected rate: **one pair per cold login** (success) plus one per rejected OCR
attempt, so success accumulates slowly (a few a day) while `failed/` fills
whenever the solver misreads.


## Observability stack (optional)

`ops/observability/` in the repo is the metrics stack —
**Prometheus + Grafana + Alertmanager** — deployed from `/docker/onesrm/obs/`
as extra services of the main compose project (`ops/` is in `.dockerignore`;
nothing here ships inside the app image). Two compose files describe it and
they are not interchangeable: `ops/observability/docker-compose.yml` is the
**self-host example** (standalone project, LAN-exposed Grafana), while the VPS
runs the sanitized fragment `ops/oclab/obs/docker-compose.obs.yml` merged onto
the box's own `/docker/onesrm/docker-compose.yml`. Design rules, first verified
live on the old lab daemon 2026-10-18 and re-checked on oclab 2026-12-09:

- **Only Grafana publishes a port, and only on the host loopback**:
  `127.0.0.1:3100` (password-gated: sign-up and anonymous access are off,
  admin is the secret file). Prometheus (9090) and Alertmanager (9093)
  publish **no host port**; reach them with `docker exec` or an SSH forward to
  the container. The Cloudflare edge never touches any of them.
- Images pinned by tag AND digest (resolved from the registry): prometheus
  v3.13.4, alertmanager v0.34.1, grafana 13.2.4. Non-root users, `cap_drop:
  ALL`, `no-new-privileges`, `mem_limit`/`pids_limit` from a measured run
  (see the compose comments for the numbers), named volumes, retention 30d
  + 2GB size cap (the root fs had 15GiB free at design time).
- The scrape target is the app's compose service name, `onesrm:8080`
  (`up{job="onesrm"} == 1`); `metrics_path:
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

### Bring-up (oclab)

The stack is part of the main compose project now; its config, rules and
secrets live under `/docker/onesrm/obs/`. One-time, on the box:

```bash
# 1. enable the app's metrics endpoint (project env file, NOT the master registry)
echo 'METRICS_SECRET=<long-random-value>' >> /docker/onesrm/.env
cd /docker/onesrm && docker compose up -d --force-recreate onesrm   # env is baked at create: a plain up -d leaves the old container Running with the OLD env
docker exec onesrm python -c "import urllib.request as u;print(u.urlopen(u.Request('http://127.0.0.1:8080/internal/metrics',headers={'X-Metrics-Token':'<value>'})).status)"
#                                                                            expect 200 (no host port exists to curl)

# 2. install the VPS topology fragment + the config-only apply script (once
#    per host; the repo copies are the source of truth)
scp ops/oclab/obs/docker-compose.obs.yml ops/oclab/onesrm-obs-apply.sh oracle:/tmp/
ssh oracle 'sudo install -m 644 /tmp/docker-compose.obs.yml /docker/onesrm/docker-compose.obs.yml'
ssh oracle 'sudo install -m 755 /tmp/onesrm-obs-apply.sh /usr/local/bin/onesrm-obs-apply.sh'

# 3. create the secret files under obs/ (never commit them — secrets/ is
#    gitignored). ORDER MATTERS: the files must exist AND be readable by each
#    container's uid BEFORE the first `up`, because Grafana seeds the admin
#    password into its volume on FIRST boot only.
mkdir -p /docker/onesrm/obs/secrets && cd /docker/onesrm/obs
printf '<the METRICS_SECRET value>'  > secrets/metrics_token     # no newline
printf '<grafana admin password>'    > secrets/grafana_admin
printf '<the ntfy topic URL incl. the template=... params from the compose file header>' > secrets/ntfy_url
#    OPTIONAL: only if you have a missed-ping (dead-man) endpoint. Without this
#    file the stack still boots and app alerts still flow; the Watchdog has
#    nowhere to beat, so that coverage is simply off until you add it.
printf '<the missed-ping URL>'       > secrets/watchdog_url
chmod 600 secrets/*

# 4. bind mounts keep host ownership: the containers run as uid 65534
#    (prometheus/alertmanager) and 472 (grafana) and CANNOT read a 600 file
#    owned by your user. Hand the files over with a one-shot container
#    (docker group membership is all that is needed, no sudo):
docker run --rm -v /docker/onesrm/obs/secrets:/s alpine:3.20 \
  sh -c 'chown 65534:65534 /s/metrics_token /s/ntfy_url; chown 472:472 /s/grafana_admin;
         [ -e /s/watchdog_url ] && chown 65534:65534 /s/watchdog_url'

# 5. activate a committed bundle by SHA — this is the only bring-up/upgrade
#    path. Never `docker compose up -d` here: a bare up reconciles
#    onesrm/onesrm-dev as well.
ssh oracle 'SSH_ORIGINAL_COMMAND="obs-apply <git-sha>" /usr/local/bin/onesrm-deploy'
ssh oracle 'docker compose -f /docker/onesrm/docker-compose.yml -f /docker/onesrm/docker-compose.obs.yml ps prometheus alertmanager grafana'
# 6. say which heartbeat mode the box is in, and fail loudly if a secret is
#    present but unusable. obs-apply runs the same check before it activates
#    anything; this is the read-only form.
ssh oracle '/usr/local/bin/onesrm-obs-apply.sh --check'
```

Re-ordering gotchas burned into the steps above: if Grafana's first boot
cannot read its password file, it seeds the DB with the fallback and the
volume remembers it forever (fix = `docker compose down grafana && docker
volume rm <project>_grafana-data && up` again, in the right order).

### Config-only apply and rollback (obs-apply)

`ops/oclab/onesrm-obs-apply.sh` is the one activation path for this bundle,
reached through the `obs-apply <sha>` verb of `onesrm-deploy`. It downloads
`ops/observability/` from that commit, verifies the five required assets, backs
the current config up to `/docker/onesrm/obs.bak-<UTC stamp>` (config dirs
only: `secrets/` is never copied, read or printed), replaces `prometheus/`,
`alertmanager/` and `grafana/`, then runs:

```bash
docker compose -f /docker/onesrm/docker-compose.yml \
  -f /docker/onesrm/docker-compose.obs.yml \
  up -d --no-deps --force-recreate prometheus alertmanager grafana
```

`--no-deps` plus the three named services is the whole guarantee: `onesrm` and
`onesrm-dev` are never recreated, and no volume is ever deleted.
`--force-recreate` is what makes it an activation — the configs are bind mounts
read at container start, and Prometheus's reload endpoint is off.

It then verifies read-only: `up{job="onesrm"}` is up, `/api/v1/rules` shows the
four expected groups, and the provisioning and dashboard files are present
inside `onesrm-grafana`. Any failure restores the backup, recreates the three
services and exits non-zero. The summary prints the revision, the bundle sha256
and each container's status.

```bash
# apply the bundle committed at <sha>
ssh oracle 'SSH_ORIGINAL_COMMAND="obs-apply <git-sha>" /usr/local/bin/onesrm-deploy'
# roll back = apply the previous bundle's sha again
ssh oracle 'SSH_ORIGINAL_COMMAND="obs-apply <previous-git-sha>" /usr/local/bin/onesrm-deploy'
```

### Access

```bash
# Grafana — loopback only on the box; forward it to your machine
#   admin password: docker exec -u 472:472 onesrm-grafana \
#                     cat /run/secrets/grafana_admin
ssh -L 3100:127.0.0.1:3100 oracle   # then open http://localhost:3100

# Prometheus / Alertmanager publish no host port — query them in the container
ssh oracle 'docker exec onesrm-prometheus wget -qO- localhost:9090/api/v1/rules'
ssh oracle 'docker exec onesrm-alertmanager wget -qO- localhost:9093/metrics'
```

### Independent checks (off-box probe and watchdog)

Two paths exist so a dead OneSRM host still produces a page. Both are
deliberately outside Alertmanager's app route.

**The public probe runs off the OneSRM host.** It is installed on the lab
host, never on oclab: a probe that dies with the box it watches has proved
nothing. "The lab host" here is the active Hermes host, not the retired lab
machine. It checks, in order and each capped at 10 s: DNS, the TLS handshake,
`GET /healthz` == 200, `GET /login` == 200 with no redirect, and that the login
body is the real form rather than a maintenance or interstitial page. Two
consecutive failures page; the first pass after a paging streak sends one
recovery message, and a failed delivery is retried on the next pass (that
message is the only all-clear, so it is not allowed to vanish). A notification
counts only when the topic answers 2xx — a 4xx or 5xx over a working connection
is not a delivery — and an exclusive lock on the state file serializes ticks, so
the timer, the cron fallback and a hand-run can never interleave their writes.

Install (on the lab host, as root):

```bash
scp ops/oclab/onesrm-public-probe.sh <lab>:/tmp/
scp ops/oclab/units/onesrm-public-probe.service ops/oclab/units/onesrm-public-probe.timer <lab>:/tmp/
ssh <lab> 'sudo install -m 755 /tmp/onesrm-public-probe.sh /usr/local/bin/onesrm-public-probe.sh'
ssh <lab> 'sudo install -m 644 /tmp/onesrm-public-probe.service /tmp/onesrm-public-probe.timer /etc/systemd/system/'
ssh <lab> 'sudo systemctl daemon-reload && sudo systemctl enable --now onesrm-public-probe.timer'
```

`ops/oclab/units/onesrm-public-probe.cron` is the fallback where systemd timers
are unavailable (`/etc/cron.d/onesrm-public-probe`, mode 644 root:root). Run
the timer OR the cron entry, never both.

State is one small JSON file, written atomically, at
`/var/lib/onesrm-public-probe/state.json` (the unit's `StateDirectory`
creates it). `--state PATH` overrides it. The file holds the consecutive
failure count, whether the current streak has already paged, the message count
and the last check time; deleting it just restarts the streak count.

Exit codes: **0** healthy, or one failure still inside the grace window
(systemd treats it as success), **1** confirmed failing streak (the alert has
already been sent, and `SuccessExitStatus=0 1` keeps an outage from showing as
a crashed unit), **2** misconfigured — no topic file, unknown argument, or a
state file it cannot write — which is the only state that should mark the unit
failed.

**Two ntfy topics, both secrets.** The probe posts to its own operator topic,
read from `PROBE_NTFY_URL_FILE` (default
`/etc/onesrm-public-probe/ntfy_url`); Alertmanager keeps
`/etc/alertmanager/secrets/ntfy_url` for app alerts. They are separate on
purpose: a broken Prometheus or Alertmanager must not be able to silence the
probe. Neither URL is in the tree, and `tests/unit/test_observability_assets.py`
fails if one is ever pasted in.

**Watchdog.** The `Watchdog` rule (`expr: vector(1)`, no `for:`) fires
forever, and the Alertmanager route `alertname="Watchdog"` sends it to the
`heartbeat` receiver only. The rule carries that name because Prometheus sets
`alertname` from the rule's name and overrides any `alertname` in `labels`
(live-proved: a rule called `OneSRMWatchdog` fired as `alertname=OneSRMWatchdog`,
so the route never matched and every beat landed on the app topic). That
receiver reads a third secret file,
`/etc/alertmanager/secrets/watchdog_url`; Alertmanager mounts the whole secrets
directory, so a new secret needs no compose edit. Point it at a **missed-ping**
service — a dead-man endpoint that pages when the ping stops. A plain ntfy topic
only displays the pings; it is not an alarm on its own.

**Three failures, three different pieces of evidence.** The app being unhealthy
raises its own alert (`OneSRMAppDown`, `up{job="onesrm"} == 0` for 5m) and the
beats keep arriving, so a heartbeat gap is never how app failure shows up.
Losing Alertmanager alone, or the whole box, stops the beats: no message is
produced anywhere, and only the missed-ping service notices. Beats that stop
while app alerts still arrive mean the Watchdog rule or its route is gone (a
misconfiguration), not an outage — that is the case `promtool` and
`onesrm-obs-apply.sh --check` are for.

**The two modes are explicit.** `onesrm-obs-apply.sh --check` prints
`heartbeat: ENABLED` or `heartbeat: DISABLED`, and exits non-zero when the file
exists but cannot be used. With the file absent the stack still boots and every
app alert still reaches ntfy; the Watchdog has nowhere to beat, so that coverage
is off and the check says so on every apply. With it present, the check proves
the file holds one http(s) URL and that uid 65534 — the user Alertmanager
actually runs as — can read it on the mounted path. That check is not optional:
Alertmanager v0.34.1 does not resolve `url_file` at load (verified against the
pinned image: it boots with the file missing, empty, or holding `not-a-url`), so
a bad secret never fails startup. It appears only as one notify error per beat
in the container log, and nothing pages.

Timing: `group_wait 10s`, `repeat_interval 5m`, `group_interval 1m` — the
effective heartbeat is one delivery every **five to six minutes**, the starting
point in plan §5.1. The repeat is an exact multiple of the group interval, and
the short flush matters: Alertmanager re-sends on a `group_interval` tick and
only once the repeat timer has elapsed, so the 5m/5m pair that looks right beats
every ten minutes instead (measured on the pinned image: 06:50:16 then
07:00:16). With a 1m flush the re-send lands within a minute of the repeat.

Give the missed-ping service a **15-minute** grace, not 10: one late beat can
stretch the gap to six minutes, and 10 minutes leaves no room for a second
delayed flush. 15 minutes tolerates two missed beats, and the page still lands
about 20 minutes after the last beat that did arrive.

Test a missed ping without breaking anything: stop the Alertmanager container
and wait. The Watchdog messages stop immediately; the page arrives one grace
period after the last beat that did land, so a 30-minute window covers the
worst case. Then start the container and confirm the pings resume. To test the
watchdog rule alone, `amtool alert add Watchdog severity=heartbeat` inside the
Alertmanager container sends one manual beat — that proves the receiver, not the
absence detection.

**Rollback.** Probe: `sudo systemctl disable --now onesrm-public-probe.timer`
(or delete `/etc/cron.d/onesrm-public-probe`), then remove
`/usr/local/bin/onesrm-public-probe.sh`. Alertmanager: `ops/oclab/onesrm-obs-apply.sh`
backs the deployed bundle up before it copies a new one — restore that backup,
`docker compose up -d alertmanager`, and the single-route config is back. The
app's own alert route is untouched by this section, so app alerting never
depends on the rollback order.

### What each panel means

The dashboard (`onesrm-observability` uid, folder OneSRM) is 53 panels
organised as eight collapsible subsystem **rows**. Collapse the rows you are not
looking at; a row expands only when that subsystem is in question.

**Liveness** — six stat panels, the first things to read when something is
wrong:
- **Scrape up** — `up{job="onesrm"}`: 1 = the endpoint answered. 0 = app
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
`ops/observability/prometheus/rules/onesrm.yml` says what firing means:

| Alert | Fires when | First action |
|---|---|---|
| OneSRMAppDown | scrape down 5m | `docker ps` + `docker logs onesrm` |
| OneSRMPushTickStale | no tick >5m, 5m sustained | `ssh oracle`, then check `/etc/cron.d/onesrm-push-tick` and `/var/log/onesrm-push-tick.log` |
| OneSRMSyncFailureRatioHigh | >20% failing, ≥10 syncs/h | read the error= breakdown |
| OneSRMParseEmpty | any parse-empty in 1h | compare a capture vs `app/portal/parsers/` |
| OneSRMSyncP95TooSlow | p95 >90s for 1h | correlate lock rejections |
| OneSRMScrapeLockRejectionsBurst | >10 in 15m, 5m sustained | check p95 + app logs |
| OneSRMPortalCooldownActive | cooldown >0 for 10m | portal health / cooldown section above |
| OneSRMHttp5xxRatioHigh | >5% of requests 5xx, ≥20 requests, 15m | Errors-by-route panel, then `docker logs onesrm` for the traceback |
| OneSRMRouteLatencyDegraded | a non-sync route p95 >5s for 30m | that route's handler: slow query, lock contention or upstream timeout |
| OneSRMWalGrowing | WAL >256MiB for 1h | a long-lived reader is blocking checkpoints — look for a stuck sync |
| OneSRMRetentionNotPruning | push_sent_log or usage_events >500k rows for 2h | the push tick's retention step is failing or the prune throws |

The rule unit tests (`onesrm.test.yml`, run by the CI promtool step) prove
each rule BOTH fires on crafted bad series and stays quiet on the matching
good one.

### Tuning

- Edit `ops/observability/prometheus/rules/onesrm.yml` in a PR — the running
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

The stack holds NO authoritative data — losing it costs only metrics history.
Volume-deleting commands are forbidden here: the observability services share
the `opensrm` project with the app, so a project-wide `down` with `-v` would
destroy the app's data volumes too. Use targeted operations instead:

```bash
# recreate ONE service after a config edit (never a bare `up`, never `down`)
cd /docker/onesrm && docker compose -f docker-compose.yml -f docker-compose.obs.yml \
  up -d --no-deps --force-recreate prometheus

# remove only the three obs containers; their named volumes survive
docker compose -f docker-compose.yml -f docker-compose.obs.yml rm -s -f prometheus alertmanager grafana

# roll the whole bundle back or forward (see "Config-only apply and rollback")
ssh oracle 'SSH_ORIGINAL_COMMAND="obs-apply <previous-git-sha>" /usr/local/bin/onesrm-deploy'

# erase metrics history on purpose: stop the three containers FIRST, then drop
# exactly these volumes
docker volume rm opensrm_prometheus-data opensrm_alertmanager-data opensrm_grafana-data
```

Every `obs-apply` leaves a config backup at `/docker/onesrm/obs.bak-<stamp>`
(secrets excluded); prune old ones by hand. The app runs with or without the
stack (the metrics endpoint returns 401 to nothing).

## Push tick (scheduler, alerting, dead-man)

**Scheduler: plain cron on oclab, the box that runs production.**
`/etc/cron.d/onesrm-push-tick` runs `/usr/local/bin/onesrm-push-tick.sh`
every minute as root. The script reads `PUSH_TICK_SECRET` from
`/docker/onesrm/.env`, POSTs `https://srm.200871.xyz/internal/push/tick`
with `X-Push-Tick` and a 25 s client timeout, and appends one line per
attempt to `/var/log/onesrm-push-tick.log`. Both files are copied from
`ops/oclab/` in this repo.

Verified 2026-11-27: ticks at 07:46, 07:47, 07:48, 07:49 and 07:50 IST, each
`200` with `{"ok": true, "mode": "live"}`. The Prometheus gauge
`onesrm_push_tick_last_success_timestamp_seconds` appeared in the same
window, so the dead-man rule below has a series to watch.

**Resolved (2026-12-09):** prod ran pre-rename `main` code until 3.1.5, which
emitted `opensrm_*` and left `onesrm_push_tick_last_success_timestamp_seconds`
without series. After the `dev`→`main` promotion, prod emits `onesrm_*` and
all 11 `OneSRM*` rules evaluate `ok`.

The two earlier schedulers are gone from the live path:

- Hermes cron `onesrm-push-tick`, id `4352c6d4be31` — **removed**
  2026-11-27, with its script `/opt/data/scripts/push-tick.sh` and its log.
  Nothing on the Hermes host drives the tick now.
- cron-job.org `onesrm-push-tick`, id `8744871` — **disabled** (last run
  2026-11-04 09:50 IST). It stays as the fallback for a broken oclab host.

The script is silent in the cron-mail sense (its output goes to `/dev/null`)
and it keeps no failure counter. It does not need one: the app's own gauge
plus the Prometheus rule are the alert path, and they sit outside the process
that fails. Failures still reach ntfy through two independent chains:

1. **Stale-tick chain** — `OneSRMPushTickStale` fires when the gauge is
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
OneSRM/push/cron/heartbeat; Kuma's `hermes Docker` monitor only saw the
container being down, not a stopped job). A missing tick was also silent for
up to ~2 min by design (the 3-failure rule).

**Implemented fix — the app itself is now the heartbeat (v1.25.x):** every
successful `POST /internal/push/tick` increments
`onesrm_push_tick_total{outcome="ok"|"error"}` and stamps the
`onesrm_push_tick_last_success_timestamp_seconds` gauge (same `app/metrics.py`
module, no PII in labels; auth-failed ticks deliberately move nothing — an
outside prober must not be able to fake scheduler liveness). The
observability stack's `OneSRMPushTickStale` rule fires when the stamp goes
>5 min stale for 5m sustained, and Alertmanager delivers it to ntfy — so the
alarm lives OUTSIDE the process that fails, which was the whole point.
Both the counter and the gauge are pinned by `tests/unit/test_push_tick.py`
(27/27) and the rule is promtool-tested both ways.

Live on oclab since 2026-11-27. The observability stack runs there, and a
direct query of `onesrm_push_tick_last_success_timestamp_seconds` through
the Prometheus container returned a fresh series, so the dead-man watches a
real value rather than nothing. A stack-free alternative — an Uptime Kuma
push monitor fed by the tick script — stays valid but is not needed.

## Upgrade notes (accumulated)

- **Observability stack (2026-10-18)** — first bring-up on the lab follows
  the exact steps in [Observability stack](#observability-stack-optional):
  set `METRICS_SECRET` in `/docker/onesrm/.env` and `docker compose up -d
  --force-recreate onesrm` (the compose file passes the key through its
  `environment:` list — without that line a .env key is never injected; and
  a plain `up -d` does not recreate, so the env stays old), copy `ops/observability/` to `/docker/onesrm/obs/`,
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
