"""Runs scripts/codex-review.js against a real git repo with a fake codex and gh."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parent / "codex-review.js"
# Answers with $FAKE/answer.json, HEAD_SHA replaced by the checkout's HEAD, and logs the directory it reviewed.
CODEX = """#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -o) o="$2"; shift ;; -C) c="$2"; shift ;; esac; shift; done
echo "$c" >> "$FAKE/calls"
[ ! -f "$FAKE/limit" ] || { echo "ERROR: $(cat "$FAKE/limit")" >&2; exit 1; }
[ ! -f "$FAKE/sleep" ] || sleep "$(cat "$FAKE/sleep")"
h="$(git -C "$c" rev-parse HEAD)"; [ ! -f "$FAKE/wrong" ] || h=0000
sed "s/HEAD_SHA/$h/" "$FAKE/answer.json" > "$o"
"""
# Answers like `claude -p --output-format json` with the same answer as structured_output, and logs its arguments.
CLAUDE = """#!/bin/sh
echo "$*" | tr '\\n' ' ' >> "$FAKE/claude-calls"; echo >> "$FAKE/claude-calls"
[ ! -f "$FAKE/claude-fails" ] || exit 1
sed "s/HEAD_SHA/$(git rev-parse HEAD)/" "$FAKE/answer.json" | jq -c '{is_error: false, structured_output: .}'
"""
GH = """#!/bin/sh
case "$*" in
  *"pr view"*) jq -n --rawfile b "$FAKE/body.md" --arg h "$(cat "$FAKE/prhead")" '{body: $b, headRefOid: $h}' ;;
  *"pr edit"*) cp "$5" "$FAKE/body.md" ;;
esac
"""
P2 = {"severity": "P2", "file": "a.go", "line": 3, "title": "bug", "scenario": "s"}
P3 = {"severity": "P3", "file": "a.go", "line": 0, "title": "nit", "scenario": "s"}


@unittest.skipUnless(shutil.which("node") and shutil.which("jq") and shutil.which("git"), "needs node, jq and git")
class CodexReviewTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        for name, text in (("codex", CODEX), ("claude", CLAUDE), ("gh", GH)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "FAKE": str(self.fake),
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        self.wt = self.tmp / "wt"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.tmp / "up.git")], check=True, env=self.env)
        subprocess.run(["git", "clone", "-q", str(self.tmp / "up.git"), str(self.wt)], check=True, env=self.env, capture_output=True)
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.git("push", "-q", "origin", "main")
        self.base = self.git("rev-parse", "HEAD")
        (self.wt / "a.go").write_text("a\n")
        self.commit("change")
        self.answer([])
        (self.fake / "body.md").write_text("Intro\n")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.wt), *args], check=True, env=self.env, capture_output=True, text=True).stdout.strip()

    def commit(self, msg: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        self.git("push", "-q", "origin", "main")
        head = self.git("rev-parse", "HEAD")
        (self.fake / "prhead").write_text(head)
        return head

    def answer(self, findings: list, risky: bool = False) -> None:
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "risky": risky, "risk": "none", "findings": findings}))

    def review(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["node", str(SCRIPT), self.base, *args], cwd=self.wt, env=self.env, capture_output=True, text=True)

    def calls(self) -> list[str]:
        f = self.fake / "calls"
        return f.read_text().splitlines() if f.exists() else []

    def test_prints_the_findings_and_counts_all_but_p3(self) -> None:
        self.answer([P2, P3], risky=True)
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        v = json.loads(r.stdout)
        self.assertEqual((v["head"], v["base"], v["counted"], v["risky"], v["reviewer"]), (self.git("rev-parse", "HEAD"), self.base, 1, True, "Codex (gpt-6.2-sol, high)"))
        self.assertEqual(self.claude_calls(), [])
        self.assertEqual(v["findings"], [P2, P3])
        # Codex reads a detached checkout, never the worktree, which may change while it runs; the copy is removed.
        self.assertNotEqual(Path(self.calls()[0]).resolve(), self.wt.resolve())
        self.assertFalse(Path(self.calls()[0]).exists())
        # The same head and base print the finished review again without another Codex run.
        self.assertEqual(json.loads(self.review().stdout), v)
        self.assertEqual(len(self.calls()), 1)

    def claude_calls(self) -> list[str]:
        f = self.fake / "claude-calls"
        return f.read_text().splitlines() if f.exists() else []

    def test_claude_reviews_only_when_codex_is_over_its_limit(self) -> None:
        (self.fake / "limit").write_text("You've hit your usage limit. Try again at Dec 11th.")
        self.answer([P2])
        r = self.review("--pr", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        v = json.loads(r.stdout)
        self.assertEqual((v["reviewer"], v["findings"], v["counted"]), ("Claude Opus 5.5 (high; Codex was over its usage limit)", [P2], 1))
        self.assertEqual(len(self.calls()), 1)  # no second Codex try against a limit
        self.assertIn("--model claude-opus-5-5 --effort high", self.claude_calls()[0])
        self.assertIn("Claude Opus 5.5 (high; Codex was over its usage limit) reviewed", (self.fake / "body.md").read_text())
        # Any other Codex failure is no review; Claude does not stand in for it, even when code Codex read mentions 429.
        (self.fake / "limit").write_text("read retry.go: backs off on 429\nstream disconnected")
        (self.wt / "a.go").write_text("c\n")
        self.commit("other")
        self.assertEqual(self.review().returncode, 3)
        self.assertEqual(len(self.claude_calls()), 1)

    def test_a_long_review_exits_75_and_a_rerun_collects_it(self) -> None:
        (self.fake / "sleep").write_text("3")
        r = self.review("--wait", "1")
        self.assertEqual(r.returncode, 75, r.stderr)
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["findings"], [])
        self.assertEqual(len(self.calls()), 1)

    def test_an_answer_about_another_commit_is_no_review(self) -> None:
        (self.fake / "wrong").touch()
        r = self.review()
        self.assertEqual(r.returncode, 3)
        self.assertEqual(len(self.calls()), 2)

    def test_refuses_an_unpushed_or_dirty_head(self) -> None:
        (self.wt / "a.go").write_text("b\n")
        self.assertEqual(self.review().returncode, 2)
        self.git("commit", "-qam", "local")
        r = self.review()
        self.assertEqual(r.returncode, 2)
        self.assertIn("push first", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_pr_body_records_a_clean_head_only_when_nothing_counts(self) -> None:
        self.answer([P2])
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        body = (self.fake / "body.md").read_text()
        self.assertTrue(body.startswith("Intro\n"), body)
        self.assertIn(f"reviewed {head} against {self.base}: 1 findings, 1 counted.\n- [P2] bug (a.go:3)\nRounds used: 1 of 3.\nClean head: none yet\n", body)
        # The fix's re-review replaces the section; a P3 alone leaves the head clean.
        (self.wt / "a.go").write_text("fixed\n")
        head = self.commit("fix")
        self.answer([P3])
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)
        body = (self.fake / "body.md").read_text()
        self.assertEqual(body.count("<!-- converge-pr:review:start -->"), 1, body)
        self.assertNotIn("[P2]", body)
        self.assertIn(f"Rounds used: 1 of 3.\nClean head: {head}\n", body)
        # A risky change is never clean here and uses no round: converge-pr reviews it.
        (self.fake / "body.md").write_text("Intro\n")
        self.answer([], risky=True)
        self.commit_change("risky")
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        self.assertIn("Not small (none): run converge-pr.\nRounds used: 0 of 3.\nClean head: none yet\n", (self.fake / "body.md").read_text())

    def test_the_re_review_lists_what_remains_and_only_p0_or_p1_blocks(self) -> None:
        self.answer([P2])
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)
        body = (self.fake / "body.md").read_text()
        self.assertIn("so these remain.\n- [P2] bug (a.go:3)\nRounds used: 1 of 3.\nClean head: " + head + "\n", body)
        (self.wt / "a.go").write_text("fixed\n")
        self.commit("fix")
        self.answer([{**P2, "severity": "P1"}])
        self.review("--pr", "1", "--last")
        self.assertIn("- [P1] bug (a.go:3)\nRounds used: 1 of 3.\nClean head: none yet\n", (self.fake / "body.md").read_text())

    def test_pr_body_keeps_a_converge_pr_count(self) -> None:
        saved = "<!-- converge-pr:review:start -->\nRounds used: 3 of 3. Handed back: P1 open\n<!-- converge-pr:review:end -->\n"
        (self.fake / "body.md").write_text(saved)
        for args in (("--pr", "1"), ("--pr", "1", "--last")):
            r = self.review(*args)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("already used 3", r.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), saved)

    def commit_change(self, msg: str) -> str:
        (self.wt / "a.go").write_text(msg + "\n")
        return self.commit(msg)

    def test_pr_body_is_left_alone_when_the_pr_is_elsewhere(self) -> None:
        (self.fake / "prhead").write_text("b" * 40)
        r = self.review("--pr", "1")
        self.assertEqual(r.returncode, 2)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")


if __name__ == "__main__":
    unittest.main()
