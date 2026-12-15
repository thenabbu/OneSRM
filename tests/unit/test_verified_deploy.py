#!/usr/bin/env python3
"""Exercise transaction durability and recovery with fake Compose operations."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "delivery", Path(__file__).resolve().parents[2] / "ops/oclab/onesrm-delivery.py"
)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


class FakeHost(host.Deployment):
    def __init__(self, directory):
        super().__init__("production", {"state_dir": directory, "container": "onesrm", "service": "onesrm"})
        self.running = {"id": "previous"}
        self.red = set()
        self.switches = []

    def inspect(self, expression):
        return self.running["id"]

    def snapshot(self):
        return "retained.db"

    def switch(self, record):
        self.running = record
        self.switches.append(record["id"])
        if record["id"] in self.red:
            raise RuntimeError("compose failed")

    def verify(self, record, *, full):
        if record != self.running or record.get("unhealthy"):
            raise RuntimeError("smoke failed")


class Transaction(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.deploy = FakeHost(directory.name)
        self.previous = self.deploy.running
        self.candidate = {"id": "candidate", "version": "4.0.0"}

    def test_candidate_commits_only_after_verification(self):
        self.deploy.apply(self.candidate, self.previous)
        self.assertEqual(host.read_json(self.deploy.verified), self.candidate)
        self.assertEqual(host.read_json(self.deploy.history)["previous"], self.previous)
        self.assertFalse(self.deploy.pending.exists())

    def test_compose_and_smoke_failures_restore_previous_image(self):
        self.deploy.red.add("candidate")
        with self.assertRaisesRegex(RuntimeError, "compose failed"):
            self.deploy.apply(self.candidate, self.previous)
        self.assertEqual(self.deploy.running, self.previous)
        self.assertFalse(self.deploy.pending.exists())
        self.deploy.red.clear()
        with self.assertRaisesRegex(RuntimeError, "smoke failed"):
            self.deploy.apply({**self.candidate, "unhealthy": True}, self.previous)
        self.assertEqual(self.deploy.switches, ["candidate", "previous", "candidate", "previous"])

    def test_interrupted_transaction_recovers_before_another_deploy(self):
        host.write_json(self.deploy.pending, {
            "candidate": self.candidate, "previous": self.previous, "snapshot": "retained.db"
        })
        self.deploy.running = self.candidate
        self.deploy.reconcile()
        self.assertEqual(self.deploy.running, self.previous)
        self.assertFalse(self.deploy.pending.exists())

    def test_operator_can_roll_back_an_unhealthy_verified_image(self):
        self.deploy.apply(self.candidate, self.previous)
        self.deploy.running = {**self.candidate, "unhealthy": True}
        self.deploy.rollback()
        self.assertEqual(self.deploy.running, self.previous)
        self.assertFalse(self.deploy.pending.exists())

    def test_failed_rollback_retains_recovery_record(self):
        self.deploy.red.update(["candidate", "previous"])
        with self.assertRaisesRegex(RuntimeError, "Rollback failed"):
            self.deploy.apply(self.candidate, self.previous)
        self.assertEqual(host.read_json(self.deploy.pending)["snapshot"], "retained.db")


if __name__ == "__main__":
    unittest.main()
