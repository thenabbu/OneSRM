#!/usr/bin/env python3
"""Host-installed digest deployer. The SSH key can invoke only one environment."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

IMAGE = "ghcr.io/thenabbu/onesrm"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
HOST_CONFIG = Path("/etc/onesrm-delivery")

SNAPSHOT = """
import os, sqlite3, sys, tempfile
with tempfile.TemporaryDirectory() as path:
    copy = path + '/snapshot.db'
    source = sqlite3.connect('file:/app/data/srm.db?mode=ro', uri=True)
    target = sqlite3.connect(copy)
    source.backup(target)
    target.close()
    source.close()
    with open(copy, 'rb') as data:
        while chunk := data.read(1024 * 1024):
            sys.stdout.buffer.write(chunk)
"""

AUTH_SMOKE = """
import json, tempfile, os, time
with tempfile.TemporaryDirectory() as path:
    os.environ['DATA_DIR'] = path
    os.environ.update(OCR_PREWARM='0', NTFY_ALERT_URL='', SRM_EGRESS_URL='', PUSH_ENABLED='0')
    from app.app import app, db, make_session_token
    with app.app_context():
        connection = db()
        connection.execute(
            'INSERT INTO users (netid, password, personal_details_json, last_fetch) VALUES (?, ?, ?, ?)',
            ('zz9999', 'unused-by-smoke', json.dumps({'Student Name': 'Synthetic Smoke Student'}), int(time.time())),
        )
        connection.commit()
        cookie = make_session_token('zz9999')
    with app.test_client() as client:
        client.set_cookie('srm_session', cookie)
        response = client.get('/')
        assert response.status_code == 200 and b'zz9999' in response.data
"""


def command(*args, timeout=180, capture=False, output=None):
    result = subprocess.run(
        args, check=True, timeout=timeout, stdout=subprocess.PIPE if capture else output,
        text=capture,
    )
    return result.stdout.strip() if capture else None


def docker(*args, **kwargs):
    return command("docker", *args, **kwargs)


def read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def write_json(path, data):
    """Replace a file atomically and persist before the next Docker mutation."""
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def locked(path):
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def version_key(version):
    return tuple(int(part) for part in version.split("."))


class Deployment:
    def __init__(self, target, config):
        self.target = target
        self.config = config
        self.state = Path(config["state_dir"])
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.active = self.state / "active.compose.json"
        self.verified = self.state / "verified.json"
        self.pending = self.state / "pending.json"
        self.history = self.state / "verified-history.json"
        self.container = config["container"]
        self.service = config["service"]

    def inspect(self, expression):
        return docker("inspect", "--format", expression, self.container, capture=True)

    def edge(self):
        for route in ("/healthz", "/login"):
            result = command(
                "curl", "--silent", "--show-error", "--max-time", "12",
                "--output", "/dev/null", "--dump-header", "-", "--write-out", "%{http_code}",
                self.config["url"] + route, capture=True, timeout=15,
            )
            headers, _, status = result.rpartition("\n")
            if status != "200":
                raise RuntimeError(f"{route} did not return 200 directly")
            if route == "/login" and not any(
                line.lower().startswith("strict-transport-security:")
                for line in headers.splitlines()
            ):
                raise RuntimeError("Missing HSTS at the public edge")

    def verify(self, record, *, full):
        if self.inspect("{{.Image}}") != record["id"]:
            raise RuntimeError("Running container image does not match the requested image")
        if self.inspect("{{.State.Health.Status}}") != "healthy":
            raise RuntimeError("Container health is not healthy")
        if full:
            self.edge()
            if record.get("revision"):
                docker("exec", "-u", "10001", "-e", "SCOPE_FEATURES=all",
                       self.container, "python", "-c", AUTH_SMOKE,
                       output=subprocess.DEVNULL, timeout=60)

    def switch(self, record):
        write_json(self.active, {"services": {self.service: {"image": record["ref"]}}})
        docker(
            "compose", "--project-name", self.config["project"],
            "--env-file", self.config["env_file"], "-f", self.config["compose"],
            "-f", str(self.active), "up", "-d", "--no-deps", "--pull", "never",
            "--wait", "--wait-timeout", "120", self.service,
            output=sys.stderr, timeout=150,
        )

    def snapshot(self):
        directory = self.state / "snapshots"
        directory.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".db", delete=False) as output:
            path = Path(output.name)
            try:
                docker("exec", "-u", "10001", self.container, "python", "-c", SNAPSHOT,
                       output=output, timeout=120)
                output.flush()
                os.fsync(output.fileno())
                with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as connection:
                    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                        raise RuntimeError("Pre-deploy SQLite integrity check failed")
                    connection.execute("SELECT count(*) FROM users").fetchone()
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        return str(path)

    def current(self):
        record = read_json(self.verified)
        if record is not None:
            self.verify(record, full=False)
            return record

        # First cutover captures the current local image ID before changing any container.
        image_id = self.inspect("{{.Image}}")
        if not DIGEST.fullmatch(image_id):
            raise RuntimeError("The bootstrap container has no verified local image ID")
        recovery = f"onesrm-recovery:{image_id.removeprefix('sha256:')}"
        docker("tag", image_id, recovery)
        record = {"ref": recovery, "id": image_id}
        self.verify(record, full=False)
        return record

    def recover(self, transaction):
        previous = transaction["previous"]
        try:
            self.switch(previous)
            self.verify(previous, full=True)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            raise RuntimeError(
                f"Rollback failed. Pending transaction remains; SQLite snapshot: {transaction['snapshot']}"
            ) from error
        write_json(self.verified, previous)
        self.pending.unlink()
        print("Previous verified image restored", file=sys.stderr)

    def apply(self, candidate, previous, *, rollback=False):
        transaction = {
            "previous": previous, "candidate": candidate, "snapshot": self.snapshot(), "rollback": rollback,
        }
        write_json(self.pending, transaction)
        try:
            self.switch(candidate)
            self.verify(candidate, full=True)
            write_json(self.verified, candidate)
        except BaseException:
            self.recover(transaction)
            raise
        self.finish(transaction)

    def reconcile(self):
        transaction = read_json(self.pending)
        if transaction is None:
            return
        # A crash after the verified record was committed can safely finish the transaction.
        if read_json(self.verified) == transaction["candidate"]:
            try:
                self.verify(transaction["candidate"], full=True)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                self.recover(transaction)
            else:
                self.finish(transaction)
        else:
            self.recover(transaction)

    def finish(self, transaction):
        history = read_json(self.history) or {}
        if not transaction.get("rollback"):
            history["previous"] = transaction["previous"]
            history["highest_version"] = transaction["candidate"]["version"]
        write_json(self.history, history)
        self.pending.unlink()

    def deploy(self, digest, revision, version):
        if not DIGEST.fullmatch(digest) or not REVISION.fullmatch(revision) or not VERSION.fullmatch(version):
            raise ValueError("Expected a SHA-256 digest, full revision and numeric version")
        previous = self.current()
        if previous.get("digest") == digest:
            if previous["revision"] != revision or previous["version"] != version:
                raise RuntimeError("Digest is already associated with a different release")
            self.verify(previous, full=True)
            print(f"verified {self.target} {digest} {revision} {version}")
            return
        if self.target == "production":
            history = read_json(self.history) or {}
            floor = history.get("highest_version")
            if floor and version_key(version) <= version_key(floor):
                raise RuntimeError("Production already verified this or a newer version")
        ref = f"{IMAGE}@{digest}"
        docker("pull", ref, output=sys.stderr)
        info = json.loads(docker("image", "inspect", ref, capture=True))[0]
        labels = info["Config"]["Labels"]
        if (info["Os"], info["Architecture"]) != ("linux", self.config["architecture"]):
            raise RuntimeError("Pulled image has the wrong OS or architecture")
        if labels.get("org.opencontainers.image.revision") != revision:
            raise RuntimeError("Pulled image has the wrong revision")
        if labels.get("org.opencontainers.image.version") != version:
            raise RuntimeError("Pulled image has the wrong version")
        candidate = {"ref": ref, "id": info["Id"], "digest": digest, "revision": revision, "version": version}
        self.apply(candidate, previous)
        print(f"verified {self.target} {digest} {revision} {version}")

    def rollback(self):
        # An operator can recover a verified deployment that became unhealthy.
        current = read_json(self.verified)
        if not current or self.inspect("{{.Image}}") != current["id"]:
            raise RuntimeError("Running container image does not match verified deployment state")
        previous = (read_json(self.history) or {}).get("previous")
        if not previous:
            raise RuntimeError("No previous image recorded")
        self.apply(previous, current, rollback=True)



def stop(signum, _frame):
    raise InterruptedError(f"Interrupted by signal {signum}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["ssh", "local"])
    parser.add_argument("target", choices=["production", "development"])
    parser.add_argument("command", nargs="*")
    args = parser.parse_args()
    if args.mode == "ssh":
        request = shlex.split(os.getenv("SSH_ORIGINAL_COMMAND", ""))
        if len(request) != 4 or request[0] != "deploy":
            parser.error("expected deploy DIGEST REVISION VERSION")
    else:
        request = args.command
        if request not in (["status"], ["rollback"]) and not (len(request) == 4 and request[0] == "deploy"):
            parser.error("expected status, rollback or deploy DIGEST REVISION VERSION")
    config = read_json(HOST_CONFIG / f"{args.target}.json")
    if config is None:
        parser.error(f"missing {args.target} host configuration")
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    deployment = Deployment(args.target, config)
    with locked(deployment.state / "deploy.lock"):
        if request == ["status"]:
            print(json.dumps({
                "verified": read_json(deployment.verified), "pending": read_json(deployment.pending),
                "running_id": deployment.inspect("{{.Image}}"),
            }))
            return
        deployment.reconcile()
        if request == ["rollback"]:
            deployment.rollback()
        else:
            deployment.deploy(*request[1:])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Deployment failed: {error}", file=sys.stderr)
        sys.exit(1)
