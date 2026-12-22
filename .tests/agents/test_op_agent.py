"""The op wrapper: which token a command gets, and which arguments."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from harness import WRAPPER

FAKE_OP = """#!/bin/sh
printf "tok=%s acct=%s" "$OP_SERVICE_ACCOUNT_TOKEN" "$OP_ACCOUNT"
for a; do printf " [%s]" "$a"; done
exit ${RC:-0}
"""
FAKE_SECURITY = """#!/bin/sh
[ -n "$LOCKED" ] && exit 36
case "$5" in
  code/project) echo ops_P ;; code/project/sub) echo ops_S ;; code/repo) echo ops_R ;; *) exit 44 ;;
esac
"""


class Wrapper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="op")))
        cls.addClassCleanup(shutil.rmtree, cls.dir)
        cls.home = cls.dir / "home"
        for folder in ("project/sub/deep", "project/other", "project2", "repo", "worktrees"):
            (cls.home / "code" / folder).mkdir(parents=True)
        wrapper = WRAPPER.read_text()
        assert "/opt/homebrew/bin/op" in wrapper
        for name, text in {"real-op": FAKE_OP, "security": FAKE_SECURITY,
                           "op": wrapper.replace("/opt/homebrew/bin/op", str(cls.dir / "real-op"))}.items():
            (cls.dir / name).write_text(text)
            (cls.dir / name).chmod(0o755)
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"],
                     ["worktree", "add", "-q", str(cls.home / "code/worktrees/feature")]):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(cls.home / "code/repo"),
                            *args], check=True, capture_output=True)

    def op(self, *args, folder="code/project", agent=True, **env):
        env = {"PATH": f"{self.dir}:/usr/bin:/bin", "HOME": str(self.home), "OP_ACCOUNT": "mine", **env}
        if agent:
            env["CLAUDECODE"] = "1"
        return subprocess.run([str(self.dir / "op"), *args], env=env, cwd=self.home / folder, capture_output=True, text=True)

    def token(self, folder, **env):
        return self.op("read", "x", folder=folder, **env).stdout.split()[0]

    def test_a_read_uses_the_token_and_drops_the_account(self):
        self.assertEqual(self.op("read", "op://a b/c", "--account", "x").stdout, "tok=ops_P acct= [read] [op://a b/c]")

    def test_the_command_after_the_dashes_is_not_changed(self):
        self.assertEqual(self.op("run", "--account=x", "--env-file=f", "--", "cmd", "--account", "keep me").stdout,
                         "tok=ops_P acct= [run] [--env-file=f] [--] [cmd] [--account] [keep me]")

    def test_all_other_use_goes_through_unchanged(self):
        for args, options in ((["read", "x"], {"agent": False}), (["item", "edit", "x"], {}), (["read", "x"], {"OP_AS_ME": "1"})):
            self.assertTrue(self.op(*args, **options).stdout.startswith("tok= acct=mine"), (args, options))

    def test_the_account_can_come_first(self):
        for account in (["--account", "x"], ["--account=x"]):
            self.assertEqual(self.op(*account, "item", "get", "y").stdout, "tok=ops_P acct= [item] [get] [y]")

    def test_the_closest_folder_wins(self):
        for folder, token in {"code/project/sub/deep": "ops_S", "code/project/other": "ops_P", "code/repo": "ops_R",
                              "code/worktrees/feature": "ops_R", "code/project2": "", "code": ""}.items():
            self.assertEqual(self.token(folder), f"tok={token}", folder)

    def test_an_existing_token(self):
        self.assertEqual(self.token("code/project", OP_SERVICE_ACCOUNT_TOKEN="other"), "tok=ops_P")
        self.assertEqual(self.token("code/project2", OP_SERVICE_ACCOUNT_TOKEN="other"), "tok=other")

    def test_messages(self):
        self.assertIn("no service account for this folder", self.op("read", "x", folder="code").stderr)
        locked = self.op("read", "x", LOCKED="1")
        self.assertEqual((locked.returncode, locked.stdout), (1, ""))
        self.assertIn("locked", locked.stderr)
        failed = self.op("read", "x", RC="7")
        self.assertEqual(failed.returncode, 7)
        self.assertIn("service account", failed.stderr)


if __name__ == "__main__":
    unittest.main()
