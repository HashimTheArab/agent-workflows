"""Runs the agents-block-sync action script against local repos, with a fake gh."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "agents-block-sync" / "action.yml"
SKILL = Path("plugins/engineering-workflows/skills/delivery-loop/SKILL.md")
STALE = "# Repo\n\n<!-- agents-block:start -->\nold\n<!-- agents-block:end -->\n"


def action_script() -> str:
    lines = ACTION.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "run: |") + 1
    body = []
    for line in lines[start:]:
        if line.strip() and not line.startswith(" " * 8):
            break
        body.append(line[8:])
    return "\n".join(body) + "\n"


class SyncActionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.upstream = self.tmp / "upstream"
        self.repo = self.tmp / "repo"
        self.gh_log = self.tmp / "gh.log"
        config = self.tmp / "gitconfig"
        config.write_text(
            "[user]\n\tname = t\n\temail = t@t\n[init]\n\tdefaultBranch = main\n"
        )
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text("""#!/bin/sh
case "$*" in
  *commits/main*) git -C "$UPSTREAM" rev-parse HEAD ;;
  *contents/*) git -C "$UPSTREAM" show "HEAD:$SKILL" ;;
  *pulls*) echo "$OPEN_BASE" ;;
  *) echo "$*" >> "$GH_LOG"; echo https://example.invalid/pull/1 ;;
esac
""")
        (bin_dir / "gh").chmod(0o755)
        (self.tmp / "runner").mkdir()
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GH_LOG": str(self.gh_log),
            "RUNNER_TEMP": str(self.tmp / "runner"),
            "PINNED": str(ROOT / "scripts" / "agents_block.py"),
            "UPSTREAM": str(self.upstream), "SKILL": str(SKILL), "MERGE": "true",
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF_TYPE": "branch",
            "FILES": "AGENTS.md",
            "CHECK": "",
            "BASE": "main",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_RUN_ID": "1",
        }
        (self.upstream / SKILL.parent).mkdir(parents=True)
        shutil.copy(ROOT / SKILL, self.upstream / SKILL)
        (self.upstream / "scripts").mkdir()
        shutil.copy(ROOT / "scripts" / "agents_block.py", self.upstream / "scripts")
        self.repo.mkdir()
        (self.repo / "AGENTS.md").write_text(STALE)
        self.git(self.repo, "init", "-q")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "init")
        self.git(self.tmp, "init", "-q", "--bare", "origin.git")
        self.git(self.repo, "remote", "add", "origin", str(self.tmp / "origin.git"))
        self.git(self.repo, "push", "-q", "origin", "main")

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True, text=True).stdout

    def run_action(self) -> subprocess.CompletedProcess[str]:
        self.git(self.upstream, "init", "-q")
        self.git(self.upstream, "add", "-A")
        self.git(self.upstream, "commit", "-qm", "rules")
        self.env["GITHUB_SHA"] = self.git(self.repo, "rev-parse", "HEAD").strip()
        cmd = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", action_script()]
        return subprocess.run(cmd, cwd=self.repo, env=self.env, capture_output=True, text=True)

    def gh_calls(self) -> str:
        return self.gh_log.read_text() if self.gh_log.exists() else ""

    def test_modules_in_the_rules_clone_are_not_imported(self) -> None:
        (self.upstream / "scripts" / "hashlib.py").write_text('raise SystemExit("planted module ran")\n')
        result = self.run_action()
        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.git(self.repo, "rev-parse", "HEAD").strip()
        self.assertIn("pr merge", self.gh_calls())
        self.assertIn(f"--match-head-commit {head}", self.gh_calls())
        self.assertIn(head, self.git(self.repo, "ls-remote", "origin", "refs/heads/agents-block-sync/*"))

    def test_manual_merge_leaves_the_new_pr_open(self) -> None:
        self.env.update(MERGE="false", OPEN_BASE="dev")
        result = self.run_action()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pr create", self.gh_calls())
        self.assertNotIn("pr merge", self.gh_calls())

        # A manually closed sync can leave its remote branch behind.
        self.git(self.repo, "checkout", "-q", "--detach", "origin/main")
        with (self.upstream / SKILL).open("a") as f:
            f.write("New source revision\\n")
        result = self.run_action()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.gh_calls().count("pr create"), 2)

    def test_existing_sync_pr_suppresses_a_second_push(self) -> None:
        self.env["OPEN_BASE"] = "main"
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already open", result.stdout)
        self.assertEqual(self.gh_calls(), "")
        self.assertNotIn("agents-block-sync", self.git(self.repo, "ls-remote", "origin"))

    def test_check_that_rewrites_the_synced_rules_stops_the_push(self) -> None:
        self.env["CHECK"] = "sed -i.bak '/^<!-- source: agent-workflows /s/sha256:/edited:/' AGENTS.md"
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("agents-block-sync", self.git(self.repo, "ls-remote", "origin"))

    def test_check_that_edits_outside_the_block_stops_the_push(self) -> None:
        self.env["CHECK"] = "echo extra >> AGENTS.md"
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.gh_calls(), "")
        self.assertNotIn("agents-block-sync", self.git(self.repo, "ls-remote", "origin"))

    def test_symlinked_file_is_refused_not_skipped(self) -> None:
        (self.repo / "docs").mkdir()
        (self.repo / "AGENTS.md").rename(self.repo / "docs" / "AGENTS.md")
        (self.repo / "AGENTS.md").symlink_to("docs/AGENTS.md")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "link")
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.gh_calls(), "")


if __name__ == "__main__":
    unittest.main()
