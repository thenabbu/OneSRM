# O2b — off-box public probe + watchdog delivery (attempt 1)

## Baseline

- Repo `thenabbu/OneSRM`, target `dev`.
- `origin/dev` after fetch = **9dfa73e68e0d6f6cc23e1b1a896346b66fc99a67**
  (`Merge pull request #408 from thenabbu/feat/obs-exporter-contract`). O3 is
  merged, so the brief's "expect the O3 merge or fa72dea1" resolves to the merge.
- Worktree `/opt/data/cache/scratch/obs-recovery-probes/wt`, branch
  `feat/obs-recovery-probes`, created with `git worktree add -b ... origin/dev`
  (not `wt.sh`, which branches from `main`). `git status` at start: clean.
- No `.venv` in the worktree; `VENV=/opt/data/opensrm-repo/.venv` for gates.
- Existing assets read before editing: `ops/observability/prometheus/rules/onesrm.yml`
  (11 rules, 5 groups), `onesrm.test.yml` (each rule proven both ways),
  `alertmanager/alertmanager.yml` (single `ntfy` receiver, `send_resolved: false`,
  `repeat_interval: 4h`), `ops/oclab/{onesrm-deploy.sh,onesrm-push-tick.sh,.cron}`,
  `tests/unit/test_observability_assets.py` (18 checks), runbook
  `## Observability stack (optional)`.

## What was built

1. `ops/oclab/onesrm-public-probe.sh` — five ordered checks (DNS via getent,
   TLS via `curl --head`, `/healthz`==200, `/login`==200 with `num_redirects`==0,
   body not maintenance and IS the login form), every network check
   `--max-time 10`. Two consecutive failures page; one recovery message after a
   paging streak; state a flat JSON written temp+rename; delivery to its own
   ntfy topic from `PROBE_NTFY_URL_FILE`. Exit 0 healthy/grace, 1 streak, 2
   misconfigured. `--selftest` drives it through stub `curl`/`getent` shims.
2. `ops/oclab/units/onesrm-public-probe.{service,timer,cron}` — oneshot +
   `OnUnitActiveSec=60s` + `Persistent=false`, `StateDirectory`,
   `SuccessExitStatus=0 1`; `/etc/cron.d` fallback.
3. `OneSRMWatchdog` (`expr: vector(1)`, no `for:`) in its own group, labels
   `alertname: Watchdog` + `severity: heartbeat`; one Alertmanager child route
   `alertname="Watchdog"` -> `heartbeat`, `group_wait 10s`, `group_interval 5m`,
   `repeat_interval 10m` (exact multiple); `heartbeat` receiver reads a second
   secret `secrets/watchdog_url`. Default route untouched.
4. `docs/runbook.md` `### Independent checks (off-box probe and watchdog)` and
   `ops/oclab/README.md` install lines.
5. Five new checks in `tests/unit/test_observability_assets.py` (18 -> 21) and the
   ntfy-literal scan widened from 3 named files to every text file under `ops/`
   plus the runbook.

## Promtool probe (the one design fact that needed proving)

`alertname: Watchdog` as a rule label DOES override the emitted label on
promtool v3.13.4, but `alert_rule_test.alertname` selects the rule by its
**declared** name. Proved in a scratch dir first:

    alert: OneSRMWatchdog + labels.alertname: Watchdog
    test: alertname: OneSRMWatchdog, exp_labels: {alertname: Watchdog}

So the rule keeps the OneSRM name, the emitted label is the plain `Watchdog`
the route matches, and the test can assert both.

## Checkpoint results (this commit)

- `bash -n` probe: clean.
- `bash ops/oclab/onesrm-public-probe.sh --selftest`: **20/20 cases, exit 0**.
- `bash scripts/ci_promtool.sh`: **all checks passed** (12 rules; config, rules
  and unit tests).
- `amtool check-config` (alertmanager v0.34.1, pinned digest): **SUCCESS**,
  2 receivers; routing tree `. -> ntfy`, `{alertname="Watchdog"} -> heartbeat`.
- assets suite: **21/21**.
- Mutation proof: six single-line regressions each turn exactly their own check
  red (repeat 12m, `for: 5m` on the Watchdog, matcher on the rule name,
  pasted ntfy topic, `SuccessExitStatus` removed, heartbeat sharing the app
  topic); clean re-run 21/21 after restoring.

## Not proved (deliberately, per the brief)

- No real POST to either ntfy topic, no real missed-ping page (would need the
  live secrets and a real dead-man service).
- Nothing installed on any host; `ops/oclab/onesrm-obs-apply.sh` untouched.
- No application code changed, so no golden drift is possible.

## Final

- PR **https://github.com/thenabbu/OneSRM/pull/411** (base `dev`, OPEN, not
  merged), head **0fe7388f0f63749e1f653510df64d0f2157f3c0b**.
- Commits: `fd660824` (the deliverable) and `0fe7388f` (docs only — the
  bring-up lists three secret files and the Watchdog needs a fourth; a missing
  `watchdog_url` does not stop Alertmanager booting, it fails that receiver's
  deliveries every 10 minutes and stays silent).
- CI at both heads: **19/19 pass**, `mergeStateStatus` CLEAN. `author-email`
  passed, so the commit is credited to the right account.
- `bash scripts/gates.sh --fast` at the final head: **GATES GREEN**.
- Evidence: `evidence/O2b/0fe7388f.../result.json`.

## Notes for the reviewer

- The Watchdog depends on a label override (`labels.alertname: Watchdog`) that
  promtool accepts and emits, but `alert_rule_test.alertname` still selects by
  the DECLARED rule name. `t_watchdog_rule` asserts the declared name, the
  emitted label, the absence of `for:`, and the promtool case. If O5 reworks the
  rules, keep those four properties.
- The heartbeat receiver's `url_file` is not created by this PR, and nothing
  here installs it. `amtool check-config` passes without it (Alertmanager reads
  url_file at send time), which is exactly why the runbook now says to create it
  first.
- `t_public_probe` executes the probe's `--selftest` inside the unit job, so a
  broken probe fails CI without touching the network.

## Attempt 2 — reviewer R1-R6 fixed

Review: `evidence/O2b/0fe7388f/review.md` (CHANGES_REQUIRED). Same branch
`feat/obs-recovery-probes`, worktree unchanged, no redesign.

- **R1 (required) — a failed recovery POST is no longer lost.** Pass branch of
  `onesrm-public-probe.sh`: a failed `notify` writes `failures=0, alerted=1` and
  returns 0, so the next passing tick sends the recovery once and disarms. The
  message no longer quotes the streak count, because on a retry that count is 0.
  New selftest cases: first failure of a new streak is grace, a new streak pages
  once, failed recovery POST stays armed, the armed recovery is sent once, the
  recovery is not sent twice. Selftest is now 27 cases, all pass.
- **R2 (required) — `write_state` is fail-closed on every path.**
  `write_state … || { echo "probe: cannot write state" >&2; exit 2; }` on the
  armed-recovery write, the clean write and the failure write. New selftest
  cases: an unwritable state path exits 2 on the healthy path and on the failing
  path. The runbook's exit-code 2 now names the state file.
- **R3 (required) — five-minute heartbeat.** `repeat_interval: 5m` on
  `group_interval: 5m`, plan §5.1's starting value and still an exact multiple.
  The runbook states the effective five-minute beat and the missed-ping grace:
  configure ~10 minutes without a beat, so one delayed delivery is tolerated and
  a page lands 10–15 minutes after the last beat. The asset suite pins
  `repeat_interval == 300s`, so a drift back to 10m fails CI.
- **R4 — `notes/build/O2b.md` is committed** (this file).
- **R5 — one copy of the install commands.** `ops/oclab/README.md` keeps one
  paragraph and links
  `docs/runbook.md#independent-checks-off-box-probe-and-watchdog`; the
  duplicated install, topic-file and verify fences are gone. `sudo -S -p ''`
  dropped from the runbook's enable line.
- **R6 — the runbook says "the lab host" is the active Hermes host, not the
  retired lab.**

Red-then-green: each fault put back in the worktree, then restored from a
backup copy.

| Fault put back | Owning check went red |
|---|---|
| arm the recovery with `failures=0, alerted=0` | selftest `the armed recovery is sent once` + `the recovery is not sent twice` (2 FAIL) |
| drop the `\|\| {…}` guard on the pass path | selftest `unwritable state path (ok path): rc=0 (want 2)` |
| drop the `\|\| {…}` guard on the fail path | selftest `unwritable state path (tls path): rc=0 (want 2)` |
| `repeat_interval: 10m` | assets `heartbeat route: … the heartbeat must beat every 5m (plan 5.1), got 10m` (20/21) |

Green after restore: selftest 27/27 rc 0, asset suite 21/21.

Commands run at this head: `bash -n` clean; `probe --selftest` 27/27;
`scripts/ci_promtool.sh` (config, 12 rules, unit tests SUCCESS);
`amtool check-config` on alertmanager v0.34.1 (SUCCESS, 2 receivers);
`tests/unit/test_observability_assets.py` 21/21;
`VENV=/opt/data/cache/scratch/obs-recovery-probes/wt/.venv bash scripts/gates.sh --fast`
(result in the PR and `evidence/O2b/<head>/result.json`).

Not proved, unchanged from attempt 1: no real ntfy POST, no missed-ping page, no
install on any host, nothing installed or deployed; the delivery tests use
localhost/fixture URLs only.

## Round 3 — the live proof, and the three bugs it found

The round-2 claims were checked by booting the pinned images against local stub
receivers (`scripts/obs_delivery_proof.sh`) and by running the real probe
against a local TLS fixture (`tests/unit/test_public_probe_fixture.py`).
Three of the claims did not hold.

**1. The Watchdog never reached the heartbeat receiver.** The fired alert
carried `alertname=OneSRMWatchdog`. Prometheus names an alert after its RULE
and overrides any `alertname` placed in `labels` — the first live run showed
both alerts arriving on `/app`:

    POST /app alertname=OneSRMWatchdog status=firing
    POST /app alertname=OneSRMProofApp status=firing

The section above ("`alertname: Watchdog` as a rule label DOES override the
emitted label") is wrong, and the promtool case that "proved" it is vacuous:
promtool IGNORES the alertname in `exp_labels` (a deliberate
`alertname: TotallyWrong` still passes). Fix: the rule is named `Watchdog`, so
the emitted label and the route matcher are the same string, and the asset
suite fails if a `labels.alertname` ever comes back.

**2. `watchdog_url` was never mounted.** Both compose files bind only the files
they list. Against the pinned image, as uid 65534:

    OLD (per-file ntfy_url only):  watchdog_url=UNREADABLE
    NEW (secrets directory):       ntfy_url=readable, watchdog_url=readable

Alertmanager v0.34.1 also does not resolve `url_file` at load: it boots with the
file missing, empty, or holding `not-a-url` (all four cases run against the
image). A bad secret is therefore silent at startup and fails one delivery at a
time. Fix: both topologies mount the secrets directory, and
`onesrm-obs-apply.sh --check` verifies the file (one http(s) URL, readable by
uid 65534) before activation.

**3. The probe counted a receiver 4xx/5xx as delivered.** `curl` exits 0 when
the transport worked, so a 500 from the topic counted as a page. Fix: only a
2xx counts; anything else leaves the alert armed and the next tick retries.
The same pass found two smaller things: the redirect check was dead code
(`num_redirects` is always 0 without `-L`), and nothing serialized overlapping
ticks. `num_redirects` is gone (a 302 is a non-200 and fails), and the state
file now has an exclusive `flock`.

Timing: with `repeat_interval: 5m` on `group_interval: 5m`, the beat repeated
every 10 minutes, not five — Alertmanager re-sends on a `group_interval` flush,
and the flush at 5m lands before the repeat timer has elapsed. The child route
now uses `group_interval: 1m` so a re-send lands within one minute of the 5m
repeat, and the runbook's grace is 15 minutes (two to three beats).
