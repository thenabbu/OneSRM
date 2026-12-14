#!/usr/bin/env python3
"""Validate scanner reports and distinguish findings from scanner failures."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import sys


def pip_findings(report):
    for item in report["dependencies"]:
        if "skip_reason" in item:
            raise ValueError(f"Python dependency was not audited: {item['name']}")
        for vulnerability in item["vulns"]:
            yield item["name"], vulnerability["id"], True, ", ".join(vulnerability["fix_versions"])


def pnpm_findings(report):
    if "error" in report or not isinstance(report["metadata"]["vulnerabilities"], dict):
        raise ValueError("Registry did not return an advisory report")
    for advisory in report["advisories"].values():
        severity = advisory["severity"]
        if severity not in {"info", "low", "moderate", "high", "critical"}:
            raise ValueError(f"Unknown severity: {severity}")
        yield advisory["module_name"], advisory["github_advisory_id"], severity in {"high", "critical"}, ""


def trivy_findings(report):
    if report["SchemaVersion"] != 2 or report["ArtifactType"] != "container_image" or not report["Results"]:
        raise ValueError("Trivy did not return results for a container image")
    for target in report["Results"]:
        for advisory in target.get("Vulnerabilities") or []:
            fixed = advisory.get("FixedVersion", "")
            yield advisory["PkgName"], advisory["VulnerabilityID"], bool(fixed), fixed


def exceptions(scanner):
    entries = json.loads(Path(".github/scan-exceptions.json").read_text())
    accepted = set()
    for entry in entries:
        if set(entry) != {"scanner", "package", "id", "reason", "owner", "expires"}:
            raise ValueError("Scan exceptions require scanner, package, id, reason, owner and expires")
        if not all(isinstance(value, str) and value.strip() for value in entry.values()):
            raise ValueError("Scan exception fields cannot be empty")
        if entry["scanner"] == scanner:
            if date.fromisoformat(entry["expires"]) < date.today():
                raise ValueError(f"Expired scan exception: {entry['id']}")
            accepted.add((entry["package"], entry["id"]))
    return accepted


def main():
    scanners = {"pip": pip_findings, "pnpm": pnpm_findings, "trivy": trivy_findings}
    parser = argparse.ArgumentParser()
    parser.add_argument("scanner", choices=scanners)
    parser.add_argument("report", type=Path)
    parser.add_argument("--status", type=int, default=0)
    args = parser.parse_args()
    if args.status not in (0, 1):
        raise ValueError(f"Scanner exited with status {args.status}")
    report = json.loads(args.report.read_text())
    if args.scanner == "pip" and not report["dependencies"]:
        raise ValueError("pip-audit returned no dependencies")
    findings = list(scanners[args.scanner](report))
    if args.status == 1 and not findings:
        raise ValueError("Scanner failed without reporting findings")
    accepted = exceptions(args.scanner)
    blocking = 0
    lines = [f"### {args.scanner} results", ""]
    for package, advisory, blocks, fixed in findings:
        allowed = (package, advisory) in accepted
        blocking += blocks and not allowed
        disposition = "accepted" if allowed else "blocking" if blocks else "reported"
        lines.append(f"- {package} {advisory} ({disposition})" + (f" fixed in {fixed}" if fixed else ""))
    lines.extend(["", f"{len(findings)} findings, {blocking} blocking."])
    print("\n".join(lines))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as output:
            print("\n".join(lines), file=output)
    return int(blocking > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as error:
        sys.exit(f"Unusable scan report: {error}")
