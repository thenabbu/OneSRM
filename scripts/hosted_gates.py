#!/usr/bin/env python3
"""Read the required GitHub checks for the current OneSRM commit."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote


PR_FIELDS = "number,state,baseRefName,headRefOid,url"
ARTIFACTS = {"web": ("web", "web-dist-patch"), "golden": ("e2e", "golden-data-patch")}


class GateError(Exception):
    pass


def command(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=45)


def checked(*args):
    result = command(*args)
    if result.returncode:
        raise GateError(result.stderr.strip() or result.stdout.strip() or f"{args[0]} failed")
    return result.stdout.strip()


def required_checks(gh, repo, base):
    path = f"repos/{repo}"
    branch = quote(base, safe="")
    legacy = command(gh, "api", f"{path}/branches/{branch}/protection/required_status_checks")
    if legacy.returncode and "HTTP 404" not in legacy.stderr:
        raise GateError(legacy.stderr.strip())
    names = set() if legacy.returncode else set(json.loads(legacy.stdout)["contexts"])
    rules = json.loads(checked(gh, "api", f"{path}/rules/branches/{branch}"))
    for rule in rules:
        if rule["type"] == "required_status_checks":
            names.update(check["context"] for check in rule["parameters"]["required_status_checks"])
    if not names:
        raise GateError(f"GitHub reports no required checks for {base}.")
    return names


def read_checks(gh, repo, number):
    result = command(gh, "pr", "checks", str(number), "-R", repo, "--required", "--json", "name,bucket,link")
    if result.stdout.strip():
        return json.loads(result.stdout)
    if "no checks reported" in result.stderr or "no required checks reported" in result.stderr:
        return []
    raise GateError(result.stderr.strip() or "GitHub did not return the PR checks.")


def verdict(checks, required):
    missing = required - {check["name"] for check in checks}
    if any(check["bucket"] not in {"pass", "skip", "pending"} for check in checks):
        return 1, missing
    if missing or any(check["bucket"] == "pending" for check in checks):
        return 3, missing
    return 0, missing


def download_patch(gh, repo, head, checks, kind):
    job, name = ARTIFACTS[kind]
    if kind == "golden" and not any(c["name"] == "web" and c["bucket"] == "pass" for c in checks):
        raise GateError("Wait for a green web check before recovering goldens for this commit.")
    failed = [c for c in checks if c["name"] == job and c["bucket"] == "fail"]
    if len(failed) != 1:
        raise GateError(f"Expected one failed {job} check on this PR head.")
    match = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/actions/runs/(\d+)(?:/job/\d+)?",
                         failed[0]["link"], flags=re.IGNORECASE)
    if not match:
        raise GateError(f"The {job} check has no GitHub Actions run link.")
    run = match.group(1)
    info = json.loads(checked(gh, "run", "view", run, "-R", repo, "--json", "headSha,event,workflowName"))
    if (info["headSha"], info["event"], info["workflowName"]) != (head, "pull_request", "Tests"):
        raise GateError("The artifact run does not match this PR head and Tests workflow.")
    with tempfile.TemporaryDirectory(prefix="onesrm-ci-") as scratch:
        checked(gh, "run", "download", run, "-R", repo, "--name", name, "--dir", scratch)
        patch = Path(scratch, f"{name}.patch")
        if not patch.is_file() or not patch.stat().st_size:
            raise GateError(f"Run {run} did not produce a {name} file.")
        with tempfile.NamedTemporaryFile(prefix=f"onesrm-{head[:8]}-", suffix=".patch", delete=False) as out:
            with patch.open("rb") as source:
                shutil.copyfileobj(source, out)
    print(out.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", nargs="?", type=int, help="PR number (default: current branch's PR)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="wait up to 35 minutes for required checks")
    mode.add_argument("--artifact", choices=ARTIFACTS, help="download a generated patch for this PR head")
    mode.add_argument("--list", action="store_true", help="show the authoritative workflow files")
    args = parser.parse_args()
    if args.list:
        print("Hosted check definitions: .github/workflows/{lint,tests,scans}.yml")
        print("Required check names are read from the PR base branch's GitHub protection.")
        return 0

    gh = shutil.which("gh") or str(Path(os.environ.get("HERMES_HOME", "/opt/data")) / "home/bin/gh")
    head = checked("git", "rev-parse", "HEAD")
    if checked("git", "status", "--porcelain"):
        raise GateError("Commit or remove working-tree edits before verifying its pushed SHA.")
    repo = checked(gh, "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    target = str(args.pr) if args.pr is not None else checked("git", "branch", "--show-current")
    if not target:
        raise GateError("Pass the PR number from a detached checkout.")
    pr = json.loads(checked(gh, "pr", "view", target, "-R", repo, "--json", PR_FIELDS))
    if pr["state"] != "OPEN" or pr["headRefOid"] != head:
        raise GateError(f"Push {head[:12]} to an open PR before checking CI. {pr['url']}")
    number = pr["number"]
    required = required_checks(gh, repo, pr["baseRefName"])
    print(f"{pr['url']}  head {head}", file=sys.stderr, flush=True)

    deadline = time.monotonic() + 35 * 60
    previous = None
    while True:
        checks = read_checks(gh, repo, number)
        fresh = json.loads(checked(gh, "pr", "view", str(number), "-R", repo, "--json", PR_FIELDS))
        if fresh != pr or checked("git", "rev-parse", "HEAD") != head or checked("git", "status", "--porcelain"):
            raise GateError("The PR or its local checkout changed while reading checks. Start again from the new head.")
        if args.artifact:
            download_patch(gh, repo, head, checks, args.artifact)
            return 0
        code, missing = verdict(checks, required)
        if (checks, missing) != previous:
            for check in sorted(checks, key=lambda value: value["name"]):
                print(f"{check['bucket']:8} {check['name']}  {check['link']}", flush=True)
            if missing:
                print(f"waiting for {', '.join(sorted(missing))}", flush=True)
            previous = (checks, missing)
        if code != 3 or not args.watch or time.monotonic() >= deadline:
            print({0: "GATES GREEN (GitHub)", 1: "GATES RED (GitHub)", 3: "GATES PENDING (GitHub)"}[code])
            return code
        time.sleep(20)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (GateError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"OneSRM hosted gates: {exc}", file=sys.stderr)
        sys.exit(2)
