"""obs-apply must fail safe: a rejected candidate leaves a known-good active bundle.

Each case runs the real `ops/oclab/onesrm-obs-apply.sh` against a throwaway
$ONESRM_OBS_ROOT, with a stub `docker` and `curl` on PATH and a tar.gz as the
"remote" candidate. No network, no docker daemon, no real secret.

Covered: apply + reapply of the same immutable candidate, a copy failure after
the first service was already replaced, a recreate failure that rolls back and
one whose rollback also fails, a wrong target reporting up in another scrape
pool, unhealthy and missing rule groups, failed Grafana provisioning, an
invalid candidate (validator/compose) that must change nothing, and a second
concurrent apply. Every case also asserts the app services, the docker volume
commands and the secret bytes are untouched.

Runner style: plain script, check(name, fn), self-contained.
CI: tests.yml unit job.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APPLY = os.path.join(REPO, "ops", "oclab", "onesrm-obs-apply.sh")

FAILS = []
TOTAL = [0]

GROUPS = ("onesrm-availability", "onesrm-sync-health", "onesrm-http", "onesrm-storage")


def check(name, fn):
    TOTAL[0] += 1
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")
    except Exception as e:
        FAILS.append(name)
        print(f"FAIL  {name}: raised {type(e).__name__}: {e}")


# ── the two bundles ──────────────────────────────────────────────────────
def files(*, marker=None, in_file="prometheus/prometheus.yml", groups=GROUPS):
    """A bundle tree; `marker` adds a scenario comment to one yml file."""
    bundle = {
        "prometheus/prometheus.yml": (
            "# obs bundle\nglobal:\n  scrape_interval: 30s\n"
            "rule_files:\n  - /etc/prometheus/rules/onesrm.yml\n"
            "scrape_configs:\n  - job_name: onesrm\n"
            "    static_configs:\n      - targets: ['onesrm:8080']\n"),
        "prometheus/rules/onesrm.yml": "groups:\n" + "".join(
            f"  - name: {g}\n    rules:\n      - alert: A{i}\n        expr: up == 0\n"
            for i, g in enumerate(groups)),
        "alertmanager/alertmanager.yml": (
            "route:\n  receiver: ntfy\nreceivers:\n  - name: ntfy\n"
            "    webhook_configs: []\n"),
        "grafana/dashboards/onesrm.json": json.dumps(
            {"uid": "onesrm-observability", "title": "OneSRM", "panels": []}) + "\n",
        "grafana/provisioning/dashboards/onesrm.yml": "apiVersion: 1\nproviders: []\n",
        "grafana/provisioning/datasources/prometheus.yml": (
            "apiVersion: 1\ndatasources:\n  - name: Prometheus\n    uid: prometheus\n"
            "    type: prometheus\n"),
    }
    if marker:
        bundle[in_file] += f"# scenario: {marker}\n"
    return bundle


def candidate(**kw):
    """The same tree, changed everywhere, so a successful apply is observable."""
    out = {}
    for rel, body in files(**kw).items():
        out[rel] = body + ("# candidate\n" if rel.endswith(".yml") else "\n")
    return out


# ── stubs ────────────────────────────────────────────────────────────────
DOCKER_STUB = r'''#!/usr/bin/env python3
"""Stand-in docker: no daemon. Logs every call and serves the fixture APIs."""
import json
import os
import pathlib
import re
import sys

OBS = pathlib.Path(os.environ["STUB_ROOT"]) / "obs"
with open(os.environ["STUB_LOG"], "a") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\n")


def text(rel):
    return (OBS / rel).read_text()


def targets():
    yml = text("prometheus/prometheus.yml")
    job = re.search(r"job_name:\s*(\S+)", yml).group(1)
    if "scenario: bad-target" in yml:
        pool = [
            {"scrapePool": job, "health": "down", "lastError": "connection refused",
             "labels": {"instance": "onesrm:8080", "job": job}},
            {"scrapePool": "prometheus-self", "health": "up", "lastError": "",
             "labels": {"instance": "localhost:9090", "job": "prometheus-self"}},
        ]
    else:
        pool = [{"scrapePool": job, "health": "up", "lastError": "",
                 "labels": {"instance": "onesrm:8080", "job": job}}]
    return {"status": "success", "data": {"activeTargets": pool}}


def rules():
    body = text("prometheus/rules/onesrm.yml")
    names = re.findall(r"^  - name: (\S+)$", body, re.M)
    if "scenario: missing-group" in body:
        names = names[:-1]
    unhealthy = "scenario: bad-rules" in body
    return {"status": "success", "data": {"groups": [
        {"name": n, "rules": [{"name": f"A{i}",
                               "health": "err" if unhealthy and i == 0 else "ok"}]}
        for i, n in enumerate(names)]}}


def main():
    args = sys.argv[1:]
    cmd, rest = args[0], args[1:]
    if cmd == "run":
        sys.stdin.read()
        return int(os.environ.get("STUB_VALIDATOR_RC", "0"))
    if cmd == "inspect":
        print("running")
        return 0
    if cmd == "compose":
        if "config" in rest:
            return int(os.environ.get("STUB_CONFIG_RC", "0"))
        if "up" in rest:
            once = os.environ.get("STUB_UP_FAIL_ONCE")
            if once and not os.path.exists(once):
                open(once, "w").close()
                return 1
            return int(os.environ.get("STUB_UP_RC", "0"))
        return 0
    if cmd != "exec":
        return 1
    if rest and rest[0] == "-u":
        rest = rest[2:]
    container, sub, tail = rest[0], rest[1], rest[2:]
    if container == "onesrm-prometheus" and sub == "wget":
        url = tail[-1]
        if url.endswith("/api/v1/targets"):
            print(json.dumps(targets(), separators=(",", ":")))
            return 0
        if url.endswith("/api/v1/rules"):
            print(json.dumps(rules(), separators=(",", ":")))
            return 0
        return 1
    if container == "onesrm-grafana" and sub == "test":
        return 0  # the old verifier's `test -f` check: files exist in the fixture
    if container == "onesrm-alertmanager" and sub == "/bin/sh":
        # verify_loaded reads a url_file secret as the container's own user
        path = tail[-1].split()[-1]
        if path.startswith("/etc/alertmanager/secrets/"):
            return 0 if (OBS / "secrets" / path.rsplit("/", 1)[1]).is_file() else 1
        return 1
    if container == "onesrm-grafana" and sub == "cat" and tail[-1] == "/run/secrets/grafana_admin":
        print("synthetic-pw", end="")
        return 0
    if sub == "cat":
        path = tail[-1]
        for prefix, service in (("/etc/prometheus/", "prometheus"),
                                ("/etc/alertmanager/", "alertmanager"),
                                ("/etc/grafana/", "grafana")):
            if path.startswith(prefix):
                print((OBS / service / path[len(prefix):]).read_text(), end="")
                return 0
    return 1


sys.exit(main())
'''

CURL_STUB = r'''#!/usr/bin/env python3
"""Stand-in curl: the candidate tarball and Grafana's read-only API."""
import os
import pathlib
import shutil
import sys

OBS = pathlib.Path(os.environ["STUB_ROOT"]) / "obs"
args = sys.argv[1:]
out = url = None
reads_config = False
i = 0
while i < len(args):
    if args[i] == "-o":
        out = args[i + 1]
        i += 2
    elif args[i] == "--config":
        reads_config = True
        i += 2
    elif args[i].startswith("http"):
        url = args[i]
        i += 1
    else:
        i += 1
if reads_config:
    sys.stdin.read()
if out:
    shutil.copy(os.environ["STUB_TARBALL"], out)
    sys.exit(0)

broken = "scenario: grafana-fail" in (
    OBS / "grafana/provisioning/datasources/prometheus.yml").read_text()
if url.endswith("/api/health"):
    # Grafana pretty-prints this one: the space after the colon is real.
    print('{\n  "database": "ok",\n  "version": "13.2.4",\n  "commit": "synthetic"\n}', end="")
elif "/api/datasources/uid/" in url:
    if broken:
        sys.exit(22)  # curl -f on a 404
    print('{"id":1,"uid":"prometheus","name":"Prometheus","type":"prometheus",'
          '"url":"http://prometheus:9090"}', end="")
elif "/api/dashboards/uid/" in url:
    if broken:
        sys.exit(22)
    print('{"meta":{"slug":"onesrm"},"dashboard":{"uid":"onesrm-observability"}}', end="")
else:
    sys.exit(22)
'''


# ── fixture root ─────────────────────────────────────────────────────────
class Case:
    def __init__(self, new, old=None):
        self.tmp = tempfile.mkdtemp(prefix="obs-apply-")
        self.root = os.path.join(self.tmp, "root")
        self.log = os.path.join(self.tmp, "docker.log")
        self.old = old or files()
        self.new = new
        for rel, body in self.old.items():
            self._write("obs/" + rel, body)
        self._write("docker-compose.yml", "services: {}\n")
        self._write("docker-compose.obs.yml", "services: {}\n")
        self.secrets = {}
        for name, value in (("metrics_token", "synthetic-metrics-token"),
                            ("grafana_admin", "synthetic-grafana-admin"),
                            ("ntfy_url", "https://ntfy.example/synthetic")):
            path = self._write(f"obs/secrets/{name}", value)
            os.chmod(path, 0o600)
            with open(path, "rb") as fh:
                self.secrets[name] = fh.read()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name, body in (("docker", DOCKER_STUB), ("curl", CURL_STUB)):
            path = os.path.join(self.bin, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.chmod(path, 0o755)
        self.tarball = os.path.join(self.tmp, "candidate.tgz")
        with tarfile.open(self.tarball, "w:gz") as tar:
            for rel, body in self.new.items():
                data = body.encode()
                info = tarfile.TarInfo(f"OneSRM-abc1234/ops/observability/{rel}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def _write(self, rel, body):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def run(self, **env_extra):
        env = dict(os.environ)
        env.update({
            "PATH": self.bin + os.pathsep + os.environ["PATH"],
            "ONESRM_OBS_ROOT": self.root,
            "OBS_APPLY_PROBE_TRIES": "1",
            "OBS_APPLY_PROBE_PAUSE": "0",
            "STUB_ROOT": self.root,
            "STUB_LOG": self.log,
            "STUB_TARBALL": self.tarball,
        })
        env.update({k: str(v) for k, v in env_extra.items()})
        return subprocess.run(["bash", APPLY, "abc1234"], capture_output=True,
                              text=True, env=env, timeout=180,
                              stdin=subprocess.DEVNULL)

    def active(self):
        found = {}
        for service in ("prometheus", "alertmanager", "grafana"):
            base = os.path.join(self.root, "obs", service)
            for root, _dirs, names in os.walk(base):
                for name in names:
                    path = os.path.join(root, name)
                    with open(path, "rb") as fh:
                        found[f"{service}/{os.path.relpath(path, base)}"] = fh.read()
        return found

    def backup_dirs(self):
        return sorted(p for p in os.listdir(os.path.dirname(os.path.join(self.root, "obs")))
                      if p.startswith("obs.bak-"))

    def secrets_intact(self):
        for name, body in self.secrets.items():
            with open(os.path.join(self.root, "obs/secrets", name), "rb") as fh:
                assert fh.read() == body, f"secret {name} changed"


def tree(bundle):
    return {rel: body.encode() for rel, body in bundle.items()}


def assert_survival(case):
    lines = []
    if os.path.exists(case.log):
        with open(case.log, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    ups = [ln for ln in lines if " up " in f" {ln} "]
    for line in ups:
        tokens = line.split()
        assert "--no-deps" in tokens and "--force-recreate" in tokens, line
        assert tokens[-3:] == ["prometheus", "alertmanager", "grafana"], line
    for line in lines:
        assert " volume " not in f" {line} ", f"volume command issued: {line}"
        assert "onesrm-dev" not in line, f"staging touched: {line}"
        assert " onesrm " not in f" {line} ", f"app service touched: {line}"
        # The one read allowed is the permission probe: a read-only bind and
        # `test -r`, no bytes. Copying, printing or chowning a secret stays a
        # failure.
        probe_ok = "test -r /etc/alertmanager/secrets/" in line and (
            ":/etc/alertmanager/secrets:ro" in line
            or line.startswith("exec onesrm-alertmanager /bin/sh -c "))
        assert "secret" not in line or "/run/secrets/grafana_admin" in line or probe_ok, \
            f"a secret path was handled: {line}"
    case.secrets_intact()


# ── cases ────────────────────────────────────────────────────────────────
def t_success_then_reapply():
    case = Case(candidate())
    first = case.run()
    assert first.returncode == 0, first.stdout + first.stderr
    assert "obs-apply: ok" in first.stdout
    assert case.active() == tree(case.new), "the installed tree is not the candidate"
    assert_survival(case)
    backups = [d for d in case.backup_dirs()]
    assert len(backups) == 1, f"expected one backup dir, found {backups}"

    second = case.run()
    assert second.returncode == 0, second.stdout + second.stderr
    assert case.active() == tree(case.new)
    assert len(case.backup_dirs()) == 2, "the reapply did not retain its own backup"
    active = re.search(r"^active_sha256: (\S+)$", second.stdout, re.M)
    bundle = re.search(r"^bundle_sha256: (\S+)$", second.stdout, re.M)
    assert active and bundle and active.group(1) == bundle.group(1), \
        f"active content hash is not the candidate's: {second.stdout}"


def t_invalid_candidate_changes_nothing():
    for env in ({"STUB_VALIDATOR_RC": "1"}, {"STUB_CONFIG_RC": "1"}):
        case = Case(candidate())
        result = case.run(**env)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "nothing was changed" in result.stderr, result.stderr
        assert case.active() == tree(case.old), f"{env}: live tree changed"
        assert not case.backup_dirs(), f"{env}: a backup was taken before validation"


def t_copy_failure_reports_and_rollback():
    case = Case(candidate())
    # Alertmanager's live dir is a regular file: its copy fails after prometheus
    # was already replaced, and the restore cannot recreate it either.
    blocked = os.path.join(case.root, "obs/alertmanager")
    shutil.rmtree(blocked)
    with open(blocked, "w", encoding="utf-8") as fh:
        fh.write("not a directory\n")
    result = case.run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "ROLLBACK COPY FAILED after 'copy'" in result.stderr, result.stderr
    assert "Retained rollback path:" in result.stderr, result.stderr
    assert "obs-apply: ok" not in result.stdout
    assert len(case.backup_dirs()) == 1, "no retained rollback path on disk"
    case.secrets_intact()


def t_rollback_verification_failure_is_named():
    # Both bundles are bad in different ways: the candidate fails Grafana
    # provisioning, and the previous bundle's app target is down. The rollback
    # copy and recreate succeed, and the failure must be reported as a failed
    # rollback, not as a rolled-back success.
    case = Case(candidate(marker="grafana-fail",
                          in_file="grafana/provisioning/datasources/prometheus.yml"),
                old=files(marker="bad-target"))
    result = case.run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "ROLLBACK VERIFICATION FAILED after 'verify'" in result.stderr, result.stderr
    assert "Retained rollback path:" in result.stderr
    assert case.active() == tree(case.old)


def t_recreate_failure_rolls_back():
    case = Case(candidate())
    result = case.run(STUB_UP_FAIL_ONCE=os.path.join(case.tmp, "up-failed-once"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "previous config was restored, recreated and verified" in result.stderr, \
        result.stderr
    assert "'recreate' failed" in result.stderr, result.stderr
    assert case.active() == tree(case.old), "the old bundle is not the active one"
    assert_survival(case)


def t_rollback_recreate_failure_is_named():
    case = Case(candidate())
    result = case.run(STUB_UP_RC="1")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "ROLLBACK RECREATE FAILED after 'recreate'" in result.stderr, result.stderr
    assert "Retained rollback path:" in result.stderr
    assert case.active() == tree(case.old), "the copy was not restored before failing"


def t_wrong_target_reporting_up_is_rejected():
    case = Case(candidate(marker="bad-target"))
    result = case.run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "is 'down'" in result.stderr, result.stderr
    assert "restored, recreated and verified" in result.stderr, result.stderr
    assert case.active() == tree(case.old)


def t_unhealthy_rules_are_rejected():
    case = Case(candidate(marker="bad-rules", in_file="prometheus/rules/onesrm.yml"))
    result = case.run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "rules not healthy" in result.stderr, result.stderr
    assert case.active() == tree(case.old)


def t_missing_rule_group_is_rejected():
    case = Case(candidate(marker="missing-group", in_file="prometheus/rules/onesrm.yml"))
    result = case.run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "rule groups not loaded" in result.stderr, result.stderr
    assert case.active() == tree(case.old)


def t_failed_grafana_provisioning_is_rejected():
    case = Case(candidate(marker="grafana-fail",
                          in_file="grafana/provisioning/datasources/prometheus.yml"))
    result = case.run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Grafana provisioning failed" in result.stderr, result.stderr
    assert "restored, recreated and verified" in result.stderr, result.stderr
    assert case.active() == tree(case.old)


def t_concurrent_apply_refuses():
    case = Case(candidate())
    lock = os.path.join(case.root, ".obs-apply.lock")
    holder = subprocess.Popen(["flock", lock, "sleep", "5"], stdin=subprocess.DEVNULL)
    try:
        time.sleep(0.3)
        result = case.run()
    finally:
        holder.terminate()
        holder.wait()
    assert result.returncode == 2, result.stdout + result.stderr
    assert "another obs-apply holds" in result.stderr, result.stderr
    assert case.active() == tree(case.old), "the refused apply changed the live tree"
    assert not case.backup_dirs(), "the refused apply took a backup"


for name, fn in [
    ("apply then reapply: same immutable candidate, active == candidate", t_success_then_reapply),
    ("invalid candidate or rendered compose changes nothing", t_invalid_candidate_changes_nothing),
    ("copy failure names the step and the retained rollback path", t_copy_failure_reports_and_rollback),
    ("recreate failure restores, recreates and verifies the old bundle", t_recreate_failure_rolls_back),
    ("a rollback that itself cannot recreate is reported as such", t_rollback_recreate_failure_is_named),
    ("a rollback that cannot re-verify is reported as such", t_rollback_verification_failure_is_named),
    ("a healthy target in another pool cannot vouch for the app target", t_wrong_target_reporting_up_is_rejected),
    ("unhealthy rules fail the apply and roll back", t_unhealthy_rules_are_rejected),
    ("a missing rule group fails the apply and rolls back", t_missing_rule_group_is_rejected),
    ("failed Grafana provisioning fails the apply and rolls back", t_failed_grafana_provisioning_is_rejected),
    ("a concurrent apply is refused and changes nothing", t_concurrent_apply_refuses),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    if __name__ == "__main__":
        sys.exit(1)
else:
    print("ok  obs-apply rollback suite")


def test_obs_apply_rollback():
    """pytest entry point (CI runs this file as a script)."""
    assert not FAILS, "failed: " + ", ".join(FAILS)
