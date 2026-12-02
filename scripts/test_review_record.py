"""Runs the Review record check against real git histories."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from review_record import check


ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class ReviewRecordTest(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo)
        self.git("init", "-q", "-b", "main")
        self.commit("a.txt", "1\n2\n3\n")
        self.git("switch", "-q", "-c", "feat")
        self.clean = self.commit("a.txt", "1\n2 feat\n3\n")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True, env=ENV).stdout.strip()

    def commit(self, path: str, text: str) -> str:
        (Path(self.repo) / path).parent.mkdir(parents=True, exist_ok=True)
        (Path(self.repo) / path).write_text(text)
        self.git("add", path)
        self.git("commit", "-q", "-m", path)
        return self.git("rev-parse", "HEAD")

    def on_main(self, path: str, text: str) -> str:
        self.git("switch", "-q", "main")
        sha = self.commit(path, text)
        self.git("switch", "-q", "feat")
        return sha

    def run_check(self, body: str, head: str | None = None, head_ref: str = "feat") -> tuple[bool, str]:
        return check(body, head or self.git("rev-parse", "HEAD"), "main", head_ref, self.repo)

    def test_exact_match_passes(self) -> None:
        self.assertTrue(self.run_check(f"x\r\nClean head: {self.clean}\r\n")[0])

    def test_older_head_fails(self) -> None:
        self.commit("a.txt", "changed\n")
        ok, reason = self.run_check(f"Clean head: {self.clean}\n")
        self.assertFalse(ok)
        self.assertIn(f"Clean head names {self.clean[:12]}", reason)

    def test_plain_merge_of_main_passes(self) -> None:
        self.on_main("b.txt", "main\n")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertEqual(self.run_check(f"Clean head: {self.clean}\n")[0], True)
        # A second update from main stacks on the first.
        self.on_main("c.txt", "main\n")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertTrue(self.run_check(f"Clean head: {self.clean}\n")[0])

    def test_server_side_merge_passes_in_either_parent_order(self) -> None:
        upstream = self.on_main("b.txt", "main\n")
        tree = self.git("merge-tree", "--write-tree", self.clean, upstream)
        for parents in ((self.clean, upstream), (upstream, self.clean)):
            merge = self.git("commit-tree", tree, "-p", parents[0], "-p", parents[1], "-m", "Merge branch 'main'")
            self.assertTrue(self.run_check(f"Clean head: {self.clean}\n", merge)[0], parents)

    def test_merge_with_a_code_change_fails(self) -> None:
        self.on_main("b.txt", "main\n")
        self.git("merge", "-q", "--no-commit", "main")
        (Path(self.repo) / "a.txt").write_text("1\n2 feat\n3 sneaked\n")
        self.git("commit", "-q", "-am", "merge")
        ok, reason = self.run_check(f"Clean head: {self.clean}\n")
        self.assertFalse(ok)
        self.assertIn("changed code beyond a plain merge", reason)

    def test_conflict_resolution_fails(self) -> None:
        self.on_main("a.txt", "1\n2 main\n3\n")
        self.git("merge", "-q", "-s", "ours", "--no-edit", "main")  # resolved by keeping our side
        ok, reason = self.run_check(f"Clean head: {self.clean}\n")
        self.assertFalse(ok)
        self.assertIn("resolved conflicts", reason)

    def test_merge_of_a_branch_not_on_main_fails(self) -> None:
        self.git("switch", "-q", "-c", "other", "main")
        self.commit("b.txt", "other\n")
        self.git("switch", "-q", "feat")
        self.git("merge", "-q", "--no-edit", "other")
        ok, reason = self.run_check(f"Clean head: {self.clean}\n")
        self.assertFalse(ok)
        self.assertIn("not on main", reason)

    def test_owner_accepted_head_passes(self) -> None:
        head = self.commit("a.txt", "changed\n")
        self.assertTrue(self.run_check(f"Clean head: owner-accepted {head}\n")[0])
        self.assertFalse(self.run_check(f"Clean head: owner-accepted {self.clean}\n")[0])

    def test_sync_pr_passes_only_for_agents_files(self) -> None:
        self.git("switch", "-q", "-c", "agents-block-sync/abc", "main")
        self.commit("AGENTS.md", "rules\n")
        self.commit("docs/AGENTS.md", "rules\n")
        self.assertTrue(self.run_check("", head_ref="agents-block-sync/abc")[0])
        self.commit("a.txt", "x\n")
        self.assertFalse(self.run_check("", head_ref="agents-block-sync/abc")[0])

    def test_missing_or_pending_record_fails(self) -> None:
        ok, reason = self.run_check("Some body\n")
        self.assertFalse(ok)
        self.assertIn("no `Clean head:` line", reason)
        for value in ("none yet", "skipped (trivial)", f"{self.clean[:12]}"):
            ok, reason = self.run_check(f"Clean head: {value}\n")
            self.assertFalse(ok, value)
            self.assertIn("no reviewed head recorded", reason)


if __name__ == "__main__":
    unittest.main()
