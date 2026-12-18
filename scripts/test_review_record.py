"""Runs the Review record check against real git histories."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review_record import check, trace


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

    def run_check(self, body: str, head: str | None = None, bases: tuple[str, ...] = ("main",)) -> tuple[bool, str]:
        return check(body, head or self.git("rev-parse", "HEAD"), list(bases), self.repo)

    def remote_check(self, body: str, remote: str,
                     bases: str = "refs/remotes/origin/main refs/remotes/origin/main") -> subprocess.CompletedProcess:
        script = Path(__file__).resolve().parent / "review_record.py"
        env = {**ENV, "BODY": body, "HEAD": self.git("rev-parse", "HEAD"), "BASE": bases,
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "init.defaultBranch", "GIT_CONFIG_VALUE_0": "main"}
        with tempfile.TemporaryDirectory() as empty:
            return subprocess.run([sys.executable, "-I", str(script), "--remote", remote],
                                  cwd=empty, env=env, capture_output=True, text=True)

    def test_record_only_verdicts_need_no_remote(self) -> None:
        for record, code in [("none yet", 1), (self.clean, 0), ("owner-accepted " + self.clean, 0)]:
            run = self.remote_check("Clean head: " + record, "missing")
            self.assertEqual(run.returncode, code, run.stdout)
            self.assertNotIn("git ", run.stdout)

    def test_remote_merge_check(self) -> None:
        self.git("config", "uploadpack.allowFilter", "true")
        remote = Path(self.repo).as_uri()
        base = self.git("rev-parse", "main")
        body = f"Clean head: {self.clean} from {base}"
        run = self.remote_check(body, remote)
        self.assertEqual(run.returncode, 0, run.stdout)
        wrong = self.remote_check(f"Clean head: {self.clean} from {self.clean}", remote)
        self.assertIn("unique reviewed merge base", wrong.stdout)
        self.on_main("a.txt", "1\n2\n3\nmain\n")
        self.git("merge", "-q", "--no-edit", "main")
        run = self.remote_check(body, remote)
        self.assertEqual(run.returncode, 0, run.stdout)
        self.commit("extra", "unreviewed")
        self.assertIn("has no review", self.remote_check(body, remote).stdout)

    def test_exact_remote_review_needs_only_the_target(self) -> None:
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("branch", "release/v1", "main")
        remote = Path(self.repo).as_uri()
        body = f"Clean head: {self.clean} from {self.git('rev-parse', 'main')}"
        bases = "refs/remotes/origin/renamed refs/remotes/origin/release/v1"
        run = self.remote_check(body, remote, bases)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.git("branch", "-f", "release/v1", self.clean)
        self.assertIn("unique reviewed merge base", self.remote_check(body, remote, bases).stdout)

    def test_remote_branch_spellings(self) -> None:
        self.git("config", "uploadpack.allowFilter", "true")
        body = f"Clean head: {self.clean} from {self.git('rev-parse', 'main')}"
        self.on_main("b.txt", "main\n")
        self.git("merge", "-q", "--no-edit", "main")
        for base in ("main", "refs/heads/main", "refs/remotes/origin/main"):
            with self.subTest(base=base):
                run = self.remote_check(body, Path(self.repo).as_uri(), base)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_only_attribute_files_are_written_for_replay(self) -> None:
        self.git("config", "uploadpack.allowFilter", "true")
        self.commit("src/a.txt", "1\n2\n3\n")
        self.git("branch", "-f", "main")
        self.commit("assets/.gitattributes/extra", "unrelated")
        self.commit("src/.gitattributes", "*.txt -merge\n")
        clean = self.commit("src/a.txt", "1\n2 feat\n3\n")
        self.on_main("src/a.txt", "1\n2\n3\nmain\n")
        self.git("merge", "-q", "--no-commit", "-s", "ours", "main")
        head = self.commit("src/a.txt", "1\n2 feat\n3\nmain\n")

        def inspect(repo, *args):
            root = Path(repo)
            self.assertEqual((root / "src/.gitattributes").read_text(), "*.txt -merge\n")
            self.assertFalse((root / "assets/.gitattributes/extra").exists())
            self.assertFalse((root / "a.txt").exists())
            self.assertFalse((root / "src/a.txt").exists())
            return trace(repo, *args)

        with patch("review_record.trace", side_effect=inspect) as replay:
            ok, reason = check(f"Clean head: {clean}", head, ["refs/remotes/origin/main"], remote=Path(self.repo).as_uri())
            replay.assert_called_once()
            self.assertFalse(ok)
            self.assertIn("resolved conflicts", reason)

    def test_remote_merge_honors_nested_union(self) -> None:
        self.git("config", "uploadpack.allowFilter", "true")
        self.commit("src/.gitattributes", "*.txt merge=union\n")
        clean = self.commit("src/a.txt", "feat\n")
        self.on_main("src/a.txt", "main\n")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertEqual((Path(self.repo) / "src/a.txt").read_text(), "feat\nmain\n")
        run = self.remote_check(f"Clean head: {clean}", Path(self.repo).as_uri())
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_remote_merge_honors_pr_attributes(self) -> None:
        self.git("config", "uploadpack.allowFilter", "true")
        clean = self.commit(".gitattributes", "a.txt -merge\n")
        self.on_main("a.txt", "1\n2\n3\nmain\n")
        self.git("merge", "-q", "--no-commit", "-s", "ours", "main")
        # This resolution matches the automatic text merge if Git ignores -merge.
        self.commit("a.txt", "1\n2 feat\n3\nmain\n")
        body = f"Clean head: {clean}"
        self.assertIn("resolved conflicts", self.run_check(body)[1])
        run = self.remote_check(body, Path(self.repo).as_uri())
        self.assertEqual(run.returncode, 1, run.stdout)
        self.assertIn("resolved conflicts", run.stdout)

    def test_exact_match_passes(self) -> None:
        self.assertTrue(self.run_check(f"x\r\nClean head: {self.clean}\r\n")[0])

    def test_older_head_fails(self) -> None:
        self.commit("a.txt", "changed\n")
        ok, reason = self.run_check(f"Clean head: {self.clean}\n")
        self.assertFalse(ok)
        self.assertIn(f"Clean head names {self.clean[:12]}", reason)

    def test_criss_cross_history_has_no_unique_reviewed_diff(self) -> None:
        left, right = self.clean, self.on_main("b.txt", "main\n")
        tree = self.git("merge-tree", "--write-tree", left, right)
        head = self.git("commit-tree", tree, "-p", left, "-p", right, "-m", "left")
        target = self.git("commit-tree", tree, "-p", right, "-p", left, "-m", "right")
        for fork in (left, right):
            body = f"Clean head: {head} from {fork}\n"
            self.assertFalse(self.run_check(body, head, (target,))[0])

    def test_plain_updates_with_multiple_current_merge_bases_fail(self) -> None:
        branch = self.git("rev-parse", "HEAD")
        main = self.on_main("b.txt", "main\n")
        self.git("switch", "-qc", "release", branch)
        self.git("merge", "-q", "--no-edit", main)
        self.git("switch", "-q", "feat")
        topic = self.commit("c.txt", "topic\n")
        self.git("merge", "-q", "--no-edit", main)
        body = f"Clean head: {topic} from {branch}\n"
        self.assertFalse(self.run_check(body, bases=("main", "release"))[0])

    def test_plain_merge_of_main_passes(self) -> None:
        body = f"Clean head: {self.clean} from {self.git('rev-parse', 'main')}\n"
        self.on_main("b.txt", "main\n")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertTrue(self.run_check(body)[0])
        # A second update from main stacks on the first.
        self.on_main("c.txt", "main\n")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertTrue(self.run_check(body)[0])

    def test_update_branch_merge_passes(self) -> None:
        upstream = self.on_main("b.txt", "main\n")
        tree = self.git("merge-tree", "--write-tree", self.clean, upstream)
        merge = self.git("commit-tree", tree, "-p", self.clean, "-p", upstream, "-m", "Merge branch 'main' into feat")
        self.assertTrue(self.run_check(f"Clean head: {self.clean}\n", merge)[0])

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

    def test_merge_of_main_into_a_release_pr_fails(self) -> None:
        # A backport into release must not pick up main-only changes under an old review.
        self.git("switch", "-q", "-c", "release", "main")
        self.git("switch", "-q", "-c", "backport")
        clean = self.commit("a.txt", "1\n2 fix\n3\n")
        self.git("switch", "-q", "main")
        self.commit("b.txt", "main only\n")
        self.git("switch", "-q", "backport")
        self.git("merge", "-q", "--no-edit", "main")
        ok, reason = self.run_check(f"Clean head: {clean}\n", bases=("main", "release"))
        self.assertFalse(ok)
        self.assertIn("not on main and release", reason)
        for default, target in (("main", "release"), ("release", "main")):
            run = self.remote_check(f"Clean head: {clean}", Path(self.repo).as_uri(), f"{default} refs/heads/{target}")
            self.assertEqual(run.returncode, 1, run.stdout)
            self.assertIn(f"not on refs/remotes/origin/{default} and refs/remotes/origin/{target}", run.stdout)

    def test_owner_accepted_head_passes(self) -> None:
        head = self.commit("a.txt", "changed\n")
        self.assertTrue(self.run_check(f"Clean head: owner-accepted {head}\n")[0])
        self.assertFalse(self.run_check(f"Clean head: owner-accepted {self.clean}\n")[0])

    def test_sync_branch_name_needs_a_review(self) -> None:
        # Sync PRs come from GITHUB_TOKEN and start no run, so a branch named like one is an ordinary PR.
        self.git("switch", "-q", "-c", "agents-block-sync/abc", "main")
        head = self.commit("AGENTS.md", "rules\n")
        env = {**ENV, "BODY": "", "HEAD": head, "BASE": "main", "HEAD_REF": "agents-block-sync/abc"}
        script = Path(__file__).resolve().parent / "review_record.py"
        run = subprocess.run([sys.executable, "-I", str(script)], cwd=self.repo, env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 1, run.stdout)

    def test_git_failure_is_an_annotation(self) -> None:
        env = {**ENV, "BODY": f"Clean head: {self.clean}\n", "HEAD": "f" * 40, "BASE": "main"}
        script = Path(__file__).resolve().parent / "review_record.py"
        run = subprocess.run([sys.executable, "-I", str(script)], cwd=self.repo, env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertRegex(run.stdout, r"^::error title=Review record::git rev-list .*\n$")

    def test_workflow_token_is_not_saved_by_inherited_helpers(self) -> None:
        wf = (Path(__file__).resolve().parents[1] / ".github/workflows/review-record.yml").read_text()
        server = "https://example.invalid"
        env = {**ENV, "HOME": self.repo, "XDG_CONFIG_HOME": self.repo, "GH_TOKEN": "dummy", "GIT_TERMINAL_PROMPT": "0"}
        for key, value in re.findall(r"^\s+(GIT_CONFIG_\w+): (.*)$", wf, re.M):
            env[key] = value.strip("'").replace("${{ github.server_url }}", server)
        self.git("config", "credential.helper", "store")

        def credential(action: str, data: str) -> str:
            return subprocess.run(["git", "credential", action], input=data, cwd=self.repo, env=env,
                                  text=True, capture_output=True, check=True).stdout

        filled = credential("fill", f"url={server}/org/repo.git\n\n")
        self.assertIn("password=dummy", filled)
        credential("approve", filled)
        self.assertFalse((Path(self.repo) / ".git-credentials").exists())

    def test_workflow_checks_out_only_the_pinned_checker(self) -> None:
        wf = (Path(__file__).resolve().parents[1] / ".github/workflows/review-record.yml").read_text()
        self.assertEqual(wf.count("uses: actions/checkout@"), 1)
        self.assertEqual(re.findall(r"^\s+path: (\S+)", wf, re.M), ["checker"])
        self.assertEqual(re.findall(r"^\s+ref: (.*)$", wf, re.M), ["${{ job.workflow_sha }}"])

    def test_workflow_bases_are_the_remote_default_branch_and_target(self) -> None:
        # A tag named like the remote branch must not stand in for it.
        wf = (Path(__file__).resolve().parents[1] / ".github/workflows/review-record.yml").read_text()
        base = re.search(r"^\s+BASE: (.*)$", wf, re.M).group(1)
        for expr in ("${{ github.event.repository.default_branch }}", "${{ github.event.pull_request.base.ref }}"):
            self.assertIn(expr, base)
            base = base.replace(expr, "main")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.git("switch", "-q", "-c", "other", "main")
        self.git("tag", "origin/main", self.commit("b.txt", "other\n"))
        self.git("switch", "-q", "feat")
        self.git("merge", "-q", "--no-edit", "other")
        ok, reason = self.run_check(f"Clean head: {self.clean}\n", bases=tuple(base.split()))
        self.assertFalse(ok)
        self.assertIn("not on", reason)

    def test_missing_or_pending_record_fails(self) -> None:
        for body in ("Some body\n", "Clean head: none yet\n", "Clean head: skipped (trivial)\n",
                     "Clean head: delta-verified\n", f"Clean head: {self.clean[:12]}\n"):
            ok, reason = self.run_check(body)
            self.assertFalse(ok, body)
            self.assertIn("no reviewed head", reason)


if __name__ == "__main__":
    unittest.main()
