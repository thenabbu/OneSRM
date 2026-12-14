#!/usr/bin/env python3
"""Resolve delivery inputs without treating GitHub API failures as missing releases."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys


VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
IMAGE = re.compile(r"ghcr\.io/thenabbu/onesrm@sha256:[0-9a-f]{64}")


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def releases():
    result = subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", f"repos/{os.environ['GITHUB_REPOSITORY']}/releases"],
        text=True,
    )
    return [item for page in json.loads(result) for item in page]


def version_tuple(tag):
    return tuple(int(part) for part in tag.removeprefix("v").split("."))


def baseline():
    records = [
        release for release in releases()
        if not release["draft"] and any(a["name"] == "release.json" for a in release["assets"])
    ]
    if records:
        record = max(records, key=lambda release: version_tuple(release["tag_name"]))
        data = json.loads(subprocess.check_output(
            ["gh", "release", "download", record["tag_name"], "--pattern", "release.json", "--output", "-"],
            text=True,
        ))
        image = data["image"]
    else:
        image = os.environ.get("BASELINE", "")
    if not IMAGE.fullmatch(image):
        raise ValueError("Set ONESRM_BOOTSTRAP_IMAGE to a verified production OCI index digest")
    return image


def main():
    version = Path("VERSION").read_text().strip()
    if not VERSION.fullmatch(version):
        raise ValueError("VERSION must be a numeric major.minor.patch")
    ref = os.environ["GITHUB_REF"]
    deliver = ref == "refs/heads/dev"
    if ref == "refs/heads/main":
        before = os.environ.get("BEFORE", "")
        if re.fullmatch(r"[0-9a-f]{40}", before) and int(before, 16):
            deliver = git("show", f"{before}:VERSION") != version
        else:
            deliver = True
        if deliver:
            published = [
                release["tag_name"] for release in releases()
                if not release["draft"] and VERSION.fullmatch(release["tag_name"].removeprefix("v"))
            ]
            if any(version_tuple(tag) >= version_tuple(version) for tag in published):
                raise ValueError(f"v{version} must be newer than all published versions")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"version={version}", file=output)
        print(f"deliver={str(deliver).lower()}", file=output)
    print(f"Delivery for {ref}: {'candidate ' + version if deliver else 'no version change'}")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["baseline"]:
            print(baseline())
        else:
            main()
    except (ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Release plan failed: {error}")
