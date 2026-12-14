#!/usr/bin/env python3
"""Regression tests for fail-closed scan reports and the release dependency chain."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class SupplyChain(unittest.TestCase):
    def scan(self, scanner, report, status=0):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            path.write_text(json.dumps(report))
            return subprocess.run(
                [sys.executable, "scripts/check_scan.py", scanner, str(path), "--status", str(status)],
                cwd=ROOT, text=True, capture_output=True,
                env={key: value for key, value in os.environ.items() if key != "GITHUB_STEP_SUMMARY"},
            )

    def test_registry_error_is_red(self):
        self.assertNotEqual(self.scan("pnpm", {"error": {"code": "E503"}}).returncode, 0)
        self.assertNotEqual(self.scan("pnpm", {}).returncode, 0)
        self.assertEqual(self.scan("pnpm", {"advisories": {}, "metadata": {"vulnerabilities": {}}}).returncode, 0)

    def test_pip_skip_and_scanner_error_are_red(self):
        skipped = {"dependencies": [{"name": "unmeasured", "skip_reason": "unknown"}]}
        self.assertNotEqual(self.scan("pip", skipped).returncode, 0)
        self.assertNotEqual(self.scan("pip", {"dependencies": [{"name": "x", "vulns": []}]}, 1).returncode, 0)

    def test_image_scanner_unfixed_risk_is_visible(self):
        advisory = {"PkgName": "test", "VulnerabilityID": "TEST-1"}
        report = {"SchemaVersion": 2, "ArtifactType": "container_image", "Results": [{"Vulnerabilities": [advisory]}]}
        result = self.scan("trivy", report)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("TEST-1 (reported)", result.stdout)
        advisory["FixedVersion"] = "1.2.3"
        self.assertEqual(self.scan("trivy", report).returncode, 1)
        report["Results"] = []
        self.assertNotEqual(self.scan("trivy", report).returncode, 0)

    def test_delivery_uses_native_verified_images(self):
        workflow = (ROOT / ".github/workflows/build.yml").read_text()
        self.assertIn("runner: ubuntu-24.04-arm", workflow)
        self.assertIn("provenance: mode=max", workflow)
        self.assertIn("sbom: true", workflow)
        self.assertIn("needs: [plan, candidate, stage]", workflow)
        self.assertIn("needs: [candidate, production]", workflow)
        self.assertNotIn("republish", workflow)


if __name__ == "__main__":
    unittest.main()
