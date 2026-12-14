#!/usr/bin/env python3
"""Require a deliberate version bump for a changed production artifact."""
from pathlib import Path
import re
import subprocess
import sys

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
RUNTIME_FILES = {"Dockerfile", ".dockerignore", "entrypoint.sh", "pyproject.toml", "uv.lock"}
RUNTIME_DIRS = ("app/", "web/", "scope_sdk/")


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


base = sys.argv[1]
before = git("show", f"{base}:VERSION")
after = Path("VERSION").read_text().strip()
if not VERSION.fullmatch(before) or not VERSION.fullmatch(after):
    sys.exit("VERSION must be a numeric major.minor.patch")
paths = git("diff", "--name-only", "--no-renames", base, "HEAD").splitlines()
changed = any(path in RUNTIME_FILES or path.startswith(RUNTIME_DIRS) for path in paths)
if changed or before != after:
    if tuple(map(int, after.split("."))) <= tuple(map(int, before.split("."))):
        sys.exit(f"Use uv version --bump <patch|minor|major>, update VERSION and commit uv.lock (current {before}).")
print(f"Promotion version {before} -> {after}")
