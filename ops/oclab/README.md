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

## onesrm-public-probe (runs OFF oclab)

The public service probe. Despite living in this directory, it is the one file
here that must **not** be installed on oclab: it watches `srm.200871.xyz` from
outside, so a dead OneSRM host cannot silence it. It runs on the lab host today
(see `docs/runbook.md#independent-checks-off-box-probe-and-watchdog` for the
checks, the state file, the exit codes and the two secret ntfy topics).

Install on the machine that is **not** oclab, as root:

```bash
scp ops/oclab/onesrm-public-probe.sh lab:/tmp/
scp ops/oclab/units/onesrm-public-probe.service ops/oclab/units/onesrm-public-probe.timer lab:/tmp/
ssh lab 'sudo install -m 755 /tmp/onesrm-public-probe.sh /usr/local/bin/onesrm-public-probe.sh'
ssh lab 'sudo install -m 644 /tmp/onesrm-public-probe.service /tmp/onesrm-public-probe.timer /etc/systemd/system/'
ssh lab 'sudo systemctl daemon-reload && sudo systemctl enable --now onesrm-public-probe.timer'
```

Without systemd timers, install `ops/oclab/units/onesrm-public-probe.cron` as
`/etc/cron.d/onesrm-public-probe` (mode 644 root:root) instead. Never both.

Then create the operator topic file, which is a secret and never lives in the
repo:

```bash
ssh lab 'sudo install -d -m 700 /etc/onesrm-public-probe'
ssh lab 'sudo sh -c "printf %s \"<the operator ntfy topic URL>\" > /etc/onesrm-public-probe/ntfy_url"'
ssh lab 'sudo chmod 600 /etc/onesrm-public-probe/ntfy_url'
```

Verify before trusting it:

```bash
ssh lab 'sudo /usr/local/bin/onesrm-public-probe.sh; echo $?'          # 0 while healthy
ssh lab 'sudo /usr/local/bin/onesrm-public-probe.sh --selftest; echo $?'  # 0, and it touches nothing
ssh lab 'sudo cat /var/lib/onesrm-public-probe/state.json'
```

A `2` means the topic file is missing or unreadable — the probe refuses to run
without delivery, because a check that cannot page is not a check.
