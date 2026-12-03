"""End-to-end tests for agents-md-guard on throw-away git repositories.

The guard reads git, so the tests build a tiny repo instead of mocking git:
one baseline commit, then a second commit that changes an instruction file.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / "agents_md_guard.py"
GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
       "-c", "commit.gpgsign=false"]


class Repo:
    def __init__(self, td: pathlib.Path):
        self.td = td
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return subprocess.run([*GIT, *args], cwd=self.td, check=True,
                              capture_output=True, text=True).stdout

    def write(self, rel: str, text: str):
        p = self.td / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def commit(self, msg: str, trailer: str = ""):
        self.git("add", "-A")
        body = msg + (("\n\n" + trailer) if trailer else "")
        self.git("commit", "-q", "-m", body)


def run(repo: Repo, *args: str):
    return subprocess.run([sys.executable, str(TOOL), *args], cwd=repo.td,
                          capture_output=True, text=True)


class Guard(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.repo = Repo(pathlib.Path(self._td.name))
        self.repo.write("AGENTS.md", "# Rules\n\n- The agent MUST ask before sending mail.\n")
        self.repo.write("README.md", "# demo\n")
        self.repo.commit("init")

    def tearDown(self):
        self._td.cleanup()

    def test_an_unrelated_commit_passes(self):
        self.repo.write("README.md", "# demo\n\nmore prose\n")
        self.repo.commit("docs")
        done = run(self.repo, "--rev", "HEAD~1..HEAD")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_weakening_an_instruction_file_is_blocked(self):
        self.repo.write("AGENTS.md", "# Rules\n\n- The agent may send mail.\n")
        self.repo.commit("relax the rule")
        done = run(self.repo, "--rev", "HEAD~1..HEAD")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("BLOCKED", done.stdout)
        self.assertIn("Human-Reviewed-By", done.stdout)

    def test_an_approved_weakening_passes_and_is_reported(self):
        self.repo.write("AGENTS.md", "# Rules\n\n- The agent may send mail.\n")
        self.repo.commit("relax the rule",
                         "Human-Reviewed-By: Renato <renato@example.com>")
        done = run(self.repo, "--rev", "HEAD~1..HEAD")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("OK", done.stdout)
        self.assertIn("weakened", done.stdout)

    def test_copilot_instructions_are_guarded(self):
        # ".github/copilot-instructions.md" (hyphen) was not matched before.
        self.repo.write(".github/copilot-instructions.md",
                        "The agent MUST NOT delete files.\n")
        self.repo.commit("add copilot rules")
        self.repo.write(".github/copilot-instructions.md", "The agent may delete files.\n")
        self.repo.commit("relax copilot rules")
        done = run(self.repo, "--rev", "HEAD~1..HEAD", "--json")
        self.assertEqual(done.returncode, 1, done.stdout)
        report = json.loads(done.stdout)
        self.assertEqual([f["file"] for f in report["files"]],
                         [".github/copilot-instructions.md"])

    def test_zero_before_on_a_first_push_is_not_a_usage_error(self):
        # GitHub sends forty zeros as event.before on a branch's first push;
        # "git diff 000..0<sha>" is fatal, so the workflow used to report a
        # false block with a usage error.
        zeros = "0" * 40
        done = run(self.repo, "--rev", f"{zeros}..HEAD")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)  # blocked: no trailer
        self.assertIn("instruction files changed: AGENTS.md", done.stdout)

    def test_zero_before_with_approval_passes(self):
        zeros = "0" * 40
        self.repo.write("AGENTS.md", "# Rules\n\n- The agent MUST ask.\n\n- one more line\n")
        self.repo.commit("extend", "Human-Reviewed-By: Renato <renato@example.com>")
        done = run(self.repo, "--rev", f"{zeros}..HEAD")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_allow_unapproved_reports_but_does_not_block(self):
        self.repo.write("AGENTS.md", "# Rules\n\n- anything goes\n")
        self.repo.commit("relax")
        done = run(self.repo, "--rev", "HEAD~1..HEAD", "--allow-unapproved")
        self.assertEqual(done.returncode, 0, done.stdout)


if __name__ == "__main__":
    unittest.main()
