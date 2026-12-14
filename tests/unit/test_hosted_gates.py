#!/usr/bin/env python3
"""Cover the hosted gate's exact-head verdict and generated-patch transport."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import hosted_gates as gates


class HostedGatesTests(unittest.TestCase):
    def test_required_checks_cannot_go_green_when_missing_or_pending(self):
        required = {"web", "e2e"}
        web = {"name": "web", "bucket": "pass"}
        self.assertEqual(gates.verdict([web], required), (3, {"e2e"}))
        for bucket, expected in [("pending", 3), ("fail", 1), ("cancel", 1), ("pass", 0)]:
            with self.subTest(bucket=bucket):
                e2e = {"name": "e2e", "bucket": bucket}
                self.assertEqual(gates.verdict([web, e2e], required), (expected, set()))

    def test_previous_head_is_rejected(self):
        previous = '{"number":1,"state":"OPEN","headRefOid":"previous","url":"pr-1"}'
        with patch.object(sys, "argv", ["hosted_gates.py", "1"]), patch.object(
            gates, "checked", side_effect=["current", "", "thenabbu/OneSRM", previous]
        ), patch.object(gates, "read_checks") as read_checks:
            with self.assertRaisesRegex(gates.GateError, "Push current to an open PR"):
                gates.main()
            read_checks.assert_not_called()

    def test_goldens_wait_for_the_correct_web_bundle(self):
        with self.assertRaisesRegex(gates.GateError, "green web check"):
            gates.download_patch("gh", "thenabbu/OneSRM", "abc", [{"name": "web", "bucket": "fail"}], "golden")

    def test_patch_contains_added_changed_and_removed_files_without_staging(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def git(*args, **kwargs):
                return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, **kwargs)

            git("init", "--quiet")
            generated = root / "generated"
            generated.mkdir()
            (generated / "old.js").write_text("old chunk\n")
            (generated / "index.js").write_text("old manifest\n")
            git("add", "generated")
            git("-c", "user.email=ci@example.invalid", "-c", "user.name=CI", "commit", "-qm", "fixture")
            (generated / "old.js").unlink()
            (generated / "new.js").write_text("new chunk\n")
            (generated / "index.js").write_text("new manifest\n")
            result = subprocess.run(
                ["bash", str(ROOT / "scripts/ci_generated_patch.sh"), "generated"],
                cwd=root, check=True, capture_output=True,
            ).stdout
            self.assertEqual(git("diff", "--cached", "--name-only").stdout, b"")
            git("restore", "generated")
            (generated / "new.js").unlink()
            git("apply", "--check", "-", input=result)
            git("apply", "-", input=result)
            self.assertEqual((generated / "new.js").read_text(), "new chunk\n")
            self.assertEqual((generated / "index.js").read_text(), "new manifest\n")
            self.assertFalse((generated / "old.js").exists())


if __name__ == "__main__":
    unittest.main()
