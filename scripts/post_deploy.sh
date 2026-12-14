#!/usr/bin/env bash
# Compare the running production image with the corresponding GitHub Release.
set -euo pipefail
tag=${1:?usage: scripts/post_deploy.sh vX.Y.Z}
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
python3 - "$tag" <<'PYTHON'
import json
import subprocess
import sys

tag = sys.argv[1]
release = json.loads(subprocess.check_output(
    ["gh", "release", "download", tag, "-R", "thenabbu/OneSRM", "-p", "release.json", "-O", "-"],
    text=True,
))
status = json.loads(subprocess.check_output(
    ["ssh", "-T", "oracle", "/usr/local/bin/onesrm-delivery", "local", "production", "status"],
    text=True,
))
verified = status["verified"] or {}
if not (
    status["pending"] is None
    and tag == f"v{release['version']}"
    and release["image"] == verified.get("ref")
    and release["revision"] == verified.get("revision")
    and status["running_id"] == verified.get("id")
):
    sys.exit("The running production image does not match the requested release.")
print(f"Verified production {tag} {release['image']} {release['revision']}")
PYTHON
