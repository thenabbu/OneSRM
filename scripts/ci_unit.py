#!/usr/bin/env python3
"""Run the standalone unit suites with one fresh data directory per process."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
STATIC = ("check_architecture.py", "check_docs.py", "check_icons.py", "check_css_classes.py")


def suites(fast):
    yield from (ROOT / "scripts" / name for name in STATIC)
    if not fast:
        yield from sorted((ROOT / "tests/unit").glob("test_*.py"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    report = ElementTree.Element("testsuite", name="onesrm-unit")
    failed = 0
    for path in suites(args.fast):
        name = str(path.relative_to(ROOT))
        print(name, flush=True)
        if args.list:
            continue
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="onesrm-unit-") as data:
            result = subprocess.run(
                [sys.executable, str(path)], cwd=ROOT,
                env={**os.environ, "DATA_DIR": data, "PYTHONPATH": str(ROOT)},
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
        case = ElementTree.SubElement(report, "testcase", name=name, time=f"{time.monotonic() - started:.3f}")
        if result.returncode:
            failed += 1
            print(result.stdout, end="")
            ElementTree.SubElement(case, "failure", message=f"exit {result.returncode}").text = result.stdout
    if not args.list and (summary := os.getenv("GITHUB_STEP_SUMMARY")):
        report.set("tests", str(len(report)))
        report.set("failures", str(failed))
        ElementTree.ElementTree(report).write(ROOT / "unit-results.xml", encoding="utf-8", xml_declaration=True)
        with Path(summary).open("a") as output:
            print(f"Unit and static suites: {len(report) - failed}/{len(report)} passed", file=output)
            for case in report:
                if case.find("failure") is not None:
                    print(f"- Failed: `{case.attrib['name']}`", file=output)
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
