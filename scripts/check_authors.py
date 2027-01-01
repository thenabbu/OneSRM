"""Check raw Git identities before a push and on the commits introduced by a PR."""
import argparse
import re
import subprocess
import sys

ALLOWED = {
    b"128571614+thenabbu@users.noreply.github.com",
    b"49699333+dependabot[bot]@users.noreply.github.com",
    b"41898282+github-actions[bot]@users.noreply.github.com",
}
COAUTHOR = re.compile(rb"^\s*co-authored-by\s*:\s*(.*)$", re.I)


def check(*revisions):
    # NUL framing keeps arbitrary message lines separate from author metadata.
    log = subprocess.check_output([
        "git", "log", "-z", "--format=%H%x00%ae%x00%B", *revisions, "--",
    ])
    fields = iter(log.split(b"\0")[:-1])
    valid = True
    for sha, author, message in zip(fields, fields, fields, strict=True):
        if author not in ALLOWED:
            print(f"{sha[:12].decode()}: unexpected author email. Check git config user.email.",
                  file=sys.stderr)
            valid = False
        for line in message.splitlines():
            trailer = COAUTHOR.match(line)
            if trailer:
                identity = re.fullmatch(rb"[^<>]+<([^<>]+)>\s*", trailer[1])
                if not identity or identity[1] not in ALLOWED:
                    print(f"{sha[:12].decode()}: remove or correct the Co-authored-by line.",
                          file=sys.stderr)
                    valid = False
    return valid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pre-push", metavar="REMOTE")
    parser.add_argument("--range", nargs=2, metavar=("BASE", "HEAD"))
    args = parser.parse_args()
    if args.range:
        base, head = args.range
        return check(f"{base}..{head}")
    if not args.pre_push:
        parser.error("expected --pre-push or --range")
    for line in sys.stdin:
        _, tip, _, old = line.split()
        if not tip.strip("0"):  # Deletion
            continue
        revisions = [tip, "--not", f"--remotes={args.pre_push}"]
        if old.strip("0"):
            revisions.append(old)
        if not check(*revisions):
            return False
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
