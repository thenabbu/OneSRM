"""Exercise the local push protocol and PR range against real Git commits."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check_authors.py"
OWNER = "128571614+thenabbu@users.noreply.github.com"
BOT = "49699333+dependabot[bot]@users.noreply.github.com"
OTHER = "other@example.invalid"
ZERO = "0" * 40


class AuthorGuard(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cwd = directory.name
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", OWNER)
        self.base = self.commit("historical", OTHER)
        self.git("update-ref", "refs/remotes/origin/dev", self.base)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.cwd, env=self.env,
                                       text=True).strip()

    def commit(self, message, email=OWNER):
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty",
                 "--author", f"Fixture <{email}>", "-m", message)
        return self.git("rev-parse", "HEAD")

    def guard(self, *args, data="", expected=0):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], input=data,
                                cwd=self.cwd, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        if expected:
            self.assertIn(":", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_owner_bots_and_existing_history(self):
        tip = self.commit(f"ok\n\nCo-authored-by: Owner <{OWNER}>", BOT)
        self.guard("--range", self.base, tip)
        self.guard("--pre-push", "origin", data=f"HEAD {tip} refs/heads/topic {ZERO}\n")

    def test_second_trailer_in_earlier_commit(self):
        self.commit(f"fix\n\nCo-authored-by: Bot <{BOT}>\nCo-Authored-By: Hermes <{OTHER}>")
        tip = self.commit("clean tip")
        self.guard("--range", self.base, tip, expected=1)
        deletion = f"(delete) {ZERO} refs/heads/old {self.base}\n"
        self.guard("--pre-push", "origin", data=deletion)
        self.guard("--pre-push", "origin", expected=1,
                   data=deletion + f"HEAD {tip} refs/heads/dev {self.base}\n")

    def test_other_author(self):
        self.guard("--range", self.base, self.commit("wrong", OTHER), expected=1)

    def test_malformed_trailer(self):
        self.guard("--range", self.base, self.commit("fix\n\nCo-authored-by: Unknown"), expected=1)


if __name__ == "__main__":
    unittest.main()
