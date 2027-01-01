"""Runs scripts/codex-review.js against a real git repo with a fake codex and gh."""

from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from review_record import check
from test_models import CLAUDE as FALLBACK, LAST, PRIMARY, RISKY, fill


SCRIPT = Path(__file__).resolve().parent / "codex-review.js"
WORKFLOW = SCRIPT.parents[1] / "plugins" / "engineering-workflows" / "workflows" / "converge-pr.js"
CODEX_NAME = f"Codex ({PRIMARY['id']}, {PRIMARY['effort']})"
CLAUDE_NAME = f"{FALLBACK['label']} ({FALLBACK['effort']}; Codex was over its usage limit)"
# Answers with $FAKE/answer.json, HEAD_SHA replaced by the checkout's HEAD, and logs the directory it reviewed.
CODEX = fill("""#!/bin/sh
case " $* " in *" --ephemeral "*) ;; *) exit 1 ;; esac
echo "$*" | tr '\n' ' ' >> "$FAKE/codex-args"
while [ $# -gt 0 ]; do case "$1" in -m) model="$2"; shift ;; -o) o="$2"; shift ;; -C) c="$2"; shift ;; esac; shift; done
echo "$c" >> "$FAKE/calls"
echo "$model" >> "$FAKE/models"
[ "$model" = @LAST.id@ ] || [ ! -f "$FAKE/limit" ] || { echo "ERROR: $(cat "$FAKE/limit")" >&2; exit 1; }
[ ! -f "$FAKE/sleep" ] || sleep "$(cat "$FAKE/sleep")"
h="$(git -C "$c" rev-parse HEAD)"; [ ! -f "$FAKE/wrong" ] || h=0000
sed "s/HEAD_SHA/$h/" "$FAKE/answer.json" > "$o"
""")
# Answers like `claude -p --output-format json` with the same answer as structured_output, and logs its arguments.
CLAUDE = """#!/bin/sh
echo "$*" | tr '\\n' ' ' >> "$FAKE/claude-calls"; echo >> "$FAKE/claude-calls"
[ ! -f "$FAKE/claude-fails" ] || { jq -n --rawfile msg "$FAKE/claude-fails" '{is_error:true,result:$msg}'; exit 1; }
sed "s/HEAD_SHA/$(git rev-parse HEAD)/" "$FAKE/answer.json" | jq -c '{is_error: false, structured_output: .}'
"""
GH = """#!/bin/sh
echo "$*" >> "$FAKE/gh-calls"
case "$*" in
  *"api "*"-X PATCH"*)
    jq -j .body > "$FAKE/body.md" ;;
  "api "*)
    f=""; prev=""; for a in "$@"; do [ "$prev" != "--jq" ] || f="$a"; prev="$a"; done
    jq -n --rawfile b "$FAKE/body.md" --arg h "$(cat "$FAKE/prhead")" --arg o "$(cat "$FAKE/prbase")" --arg r "$(cat "$FAKE/prbaseref" 2>/dev/null || echo main)" \\
      '{body: $b, head: {sha: $h}, base: {sha: $o, ref: $r, repo: {default_branch: "main"}}}' |
      if [ -n "$f" ]; then jq -r "$f"; else cat; fi ;;
  *) echo "unexpected gh call: $*" >&2; exit 99 ;;
esac
"""
P2 = {"correctness": False, "severity": "P2", "file": "a.go", "line": 3, "title": "bug", "scenario": "s"}
P3 = {"correctness": False, "severity": "P3", "file": "a.go", "line": 0, "title": "nit", "scenario": "s"}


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
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        self.env = {**base_env, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "FAKE": str(self.fake),
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        self.wt = self.tmp / "wt"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.tmp / "up.git")], check=True, env=self.env)
        subprocess.run(["git", "clone", "-q", str(self.tmp / "up.git"), str(self.wt)], check=True, env=self.env, capture_output=True)
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.git("push", "-q", "origin", "main")
        self.base = self.git("rev-parse", "HEAD")
        (self.fake / "prbase").write_text(self.base)
        (self.wt / "a.go").write_text("a\n")
        self.commit("change")
        self.answer([])
        (self.fake / "body.md").write_text("Intro\n")

    def test_standalone_install_respects_existing_commands(self) -> None:
        install = SCRIPT.parents[1] / "install.sh"
        directory = self.tmp / "custom bin"
        directory.mkdir()
        self.env.update(AGENT_WORKFLOWS_BIN=str(directory), PATH=f"{directory}:{self.env['PATH']}")
        review, workflow = directory / "codex-review", directory / "converge-pr"
        review.write_text("mine")
        self.assertNotEqual(subprocess.run([install], env=self.env, capture_output=True).returncode, 0)
        self.assertFalse(workflow.is_symlink())
        self.assertEqual(review.read_text(), "mine")
        review.unlink()
        for _ in range(2):
            subprocess.run([install], env=self.env, capture_output=True, check=True)
        run = subprocess.run(["codex-review", self.base, "--done", "check a.go"], cwd=self.wt,
                             env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(run.stdout)["head"], self.git("rev-parse", "HEAD"))
        workflow.unlink()
        workflow.symlink_to("another checkout")
        subprocess.run([install, "--uninstall"], env=self.env, check=True)
        self.assertEqual(os.readlink(workflow), "another checkout")
        self.assertFalse(review.is_symlink())

    def test_opencode_install_links_skills_and_uninstalls_only_its_links(self) -> None:
        install = SCRIPT.parents[1] / "install.sh"
        directory = self.tmp / "custom bin"
        directory.mkdir()
        config = self.tmp / "config"
        skills = SCRIPT.parents[1] / "plugins" / "engineering-workflows" / "skills"
        names = sorted(p.name for p in skills.iterdir() if p.is_dir())
        target = config / "opencode" / "skills"
        target.mkdir(parents=True)
        (target / names[0]).write_text("mine")
        env = {**self.env, "AGENT_WORKFLOWS_BIN": str(directory), "XDG_CONFIG_HOME": str(config)}
        self.assertNotEqual(subprocess.run([install, "--opencode"], env=env, capture_output=True).returncode, 0)
        self.assertFalse((directory / "converge-pr").exists())
        (target / names[0]).unlink()
        for _ in range(2):
            subprocess.run([install, "--opencode"], env=env, check=True, capture_output=True)
        for name in names:
            self.assertEqual(os.readlink(target / name), str(skills / name))
        (target / names[0]).unlink()
        (target / names[0]).symlink_to("another checkout")
        subprocess.run([install, "--opencode", "--uninstall"], env=env, check=True, capture_output=True)
        self.assertEqual(os.readlink(target / names[0]), "another checkout")
        self.assertFalse((target / names[-1]).is_symlink())

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.wt), *args], check=True, env=self.env, capture_output=True, text=True).stdout.strip()

    def commit(self, msg: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        self.git("push", "-q", "origin", "main")
        head = self.git("rev-parse", "HEAD")
        (self.fake / "prhead").write_text(head)
        return head

    def push_empty_commit(self) -> None:
        self.git("commit", "-q", "--allow-empty", "-m", "same blocked tree")
        self.git("push", "-q", "origin", "main")
        (self.fake / "prhead").write_text(self.git("rev-parse", "HEAD"))

    def answer(self, findings: list, risky: bool = False) -> None:
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "risky": risky, "risk": "none", "evidence": ["checked a.go"], "findings": findings}))

    def review(self, *args: str, base: str = "", cwd: Path | None = None) -> subprocess.CompletedProcess:
        if "--pr" in args and "--done" not in args:
            args = (*args, "--done", "show the requested value")
        return subprocess.run(["node", str(SCRIPT), base or self.base, *args], cwd=cwd or self.wt, env=self.env, capture_output=True, text=True)

    def calls(self) -> list[str]:
        f = self.fake / "calls"
        return f.read_text().splitlines() if f.exists() else []

    def test_same_head_different_request_needs_new_evidence(self) -> None:
        for request in ("original", "corrected", "corrected"):
            r = self.review("--done", request, "--opus-first")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.claude_calls()), 2)
        self.assertIn("corrected", self.claude_calls()[-1])
        missing = self.review("--done", "corrected\nsecond outcome", "--pr", "1")
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")

    def test_prints_the_findings_and_counts_all_but_p3(self) -> None:
        self.answer([P2, P3], risky=True)
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        v = json.loads(r.stdout)
        self.assertEqual((v["head"], v["base"], v["counted"], v["risky"], v["reviewer"]), (self.git("rev-parse", "HEAD"), self.base, 1, True, CODEX_NAME))
        self.assertEqual(self.claude_calls(), [])
        self.assertEqual(v["findings"], [P2, P3])
        self.assertNotIn("handoff", v)
        self.assertNotIn("beforeReply", v)
        # Codex reads a detached checkout, never the worktree, which may change while it runs; the copy is removed.
        self.assertNotEqual(Path(self.calls()[0]).resolve(), self.wt.resolve())
        self.assertFalse(Path(self.calls()[0]).exists())
        # The same head and base print the finished review again without another Codex run.
        self.assertEqual(json.loads(self.review().stdout), v)
        self.assertEqual(len(self.calls()), 1)

    def claude_calls(self) -> list[str]:
        f = self.fake / "claude-calls"
        return f.read_text().splitlines() if f.exists() else []

    def test_focused_owner_message_names_scope_and_keeps_the_whole_review_in_view(self) -> None:
        self.answer([dict(P2, title="a | b\non save")])
        r = self.review("--since", self.base)
        self.assertEqual(r.returncode, 0, r.stderr)
        v = json.loads(r.stdout)
        self.assertIn(self.base[:12], v["handoff"])
        self.assertIn(v["head"][:12], v["handoff"])
        self.assertIn("| Finding | Status | Was it right? |", v["handoff"])
        self.assertIn("| 1 P2 a &#124; b on save | Open |", v["handoff"])
        self.assertIn("whole-PR", v["beforeReply"])

    def test_failed_body_edit_still_prints_the_completed_review(self) -> None:
        (self.tmp / "bin" / "gh").write_text(GH.replace('jq -j .body > "$FAKE/body.md"', 'exit 1'))
        self.answer([P2])
        r = self.review("--pr", "1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("gh api -X PATCH", r.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")
        self.assertIn("Independent reviewer status", r.stdout)
        v = json.loads(r.stdout)
        self.assertIn(CODEX_NAME, v["handoff"])
        self.assertIn("| 1 P2 bug | Open | Unresolved |", v["handoff"])
        self.assertIn("in chat", v["beforeReply"])

        # A failed initial PR read also preserves the completed review handoff on stdout.
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\nexit 1\n")
        r2 = self.review("--pr", "1")
        self.assertEqual(r2.returncode, 2)
        self.assertIn("gh api repos/", r2.stderr)
        v2 = json.loads(r2.stdout)
        self.assertIn(CODEX_NAME, v2["handoff"])
        self.assertIn("| 1 P2 bug | Open | Unresolved |", v2["handoff"])

    def test_closed_stdout_still_records_the_completed_review(self) -> None:
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as pipe:
            result = subprocess.run(["node", SCRIPT, self.base, "--pr", "1", "--done", "show the requested value"],
                                    cwd=self.wt, env=self.env, stdout=pipe, stderr=subprocess.PIPE, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EPIPE", result.stderr)
        self.assertIn(f"Clean head: {self.git('rev-parse', 'HEAD')} from {self.base}", (self.fake / "body.md").read_text())

    def test_reuses_unchanged_files_on_a_new_head(self) -> None:
        self.assertEqual(self.review().returncode, 0)
        idle = self.wt / ".git" / "codex-review-idle"
        saved = self.tmp / "saved"
        os.link(idle / "a.go", saved)
        (self.wt / "b.go").write_text("new\n")
        head = self.commit("add b")
        r = self.review("--since", self.base)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["head"], head)
        self.assertIn("| No findings |", json.loads(r.stdout)["handoff"])
        self.assertTrue(saved.samefile(idle / "a.go"))
        self.assertEqual((idle / "b.go").read_text(), "new\n")
        self.assertEqual(len(set(self.calls())), 2)
        self.assertTrue(all(not Path(c).exists() for c in self.calls()))

    def test_discards_contaminated_checkout(self) -> None:
        (self.wt / ".gitignore").write_text("ignored\n")
        self.commit("ignore")
        idle = self.wt / ".git" / "codex-review-idle"
        self.assertEqual(self.review().returncode, 0)
        for name in ("ignored", "untracked", "a.go", "assume-unchanged", "skip-worktree"):
            with self.subTest(name=name):
                hidden = name in ("assume-unchanged", "skip-worktree")
                if hidden:
                    self.git("-C", str(idle), "update-index", f"--{name}", "a.go")
                (idle / ("a.go" if hidden else name)).write_text("left over\n")
                (self.wt / "b.go").write_text(name)
                self.commit(name)
                r = self.review()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual((idle / "a.go").read_text(), "a\n")
                self.assertFalse((idle / "untracked").exists())
                self.assertFalse((idle / "ignored").exists())

    def test_symlinked_idle_does_not_move_or_delete_another_worktree(self) -> None:
        other = self.tmp / "other-wt"
        self.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
        (other / "dirty.txt").write_text("keep me\n")
        idle = self.wt / ".git" / "codex-review-idle"
        os.symlink(other, idle)
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(idle.is_symlink())
        self.assertEqual((other / "dirty.txt").read_text(), "keep me\n")

    def test_discards_files_left_inside_uninitialized_submodule(self) -> None:
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},sub")
        (self.wt / "sub").mkdir()
        self.git("commit", "-qm", "add submodule")
        self.git("push", "-q", "origin", "HEAD")
        idle = self.wt / ".git" / "codex-review-idle"
        self.assertEqual(self.review().returncode, 0)
        (idle / "sub" / "stale.txt").write_text("stale\n")
        (self.wt / "b.go").write_text("next\n")
        self.commit("next")
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((idle / "sub" / "stale.txt").exists())

    def test_reuses_checkout_when_show_stash_is_enabled(self) -> None:
        self.git("config", "status.showStash", "true")
        (self.wt / "a.go").write_text("stashed\n")
        self.git("stash", "push", "-q")
        self.assertEqual(self.review().returncode, 0)
        idle = self.wt / ".git" / "codex-review-idle"
        saved = self.tmp / "saved-stash"
        os.link(idle / "a.go", saved)
        (self.wt / "b.go").write_text("next\n")
        self.commit("next")
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(saved.samefile(idle / "a.go"))

    def test_overlapping_heads_keep_their_own_checkout(self) -> None:
        self.assertEqual(self.review().returncode, 0)
        (self.wt / "a.go").write_text("first\n")
        first = self.commit("first")
        (self.tmp / "bin" / "codex").write_text(CODEX.replace('echo "$c"', '''
if [ "$(cat "$c/a.go")" = first ]; then
    touch "$FAKE/started"
    while [ ! -f "$FAKE/release" ]; do sleep 0.1; done
fi
echo "$c"'''))
        run = subprocess.Popen(["node", SCRIPT, self.base], cwd=self.wt, env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            until = time.monotonic() + 10
            while not (self.fake / "started").exists() and time.monotonic() < until:
                time.sleep(0.05)
            self.assertTrue((self.fake / "started").exists())
            (self.wt / "a.go").write_text("second\n")
            second = self.commit("second")
            r = self.review("--wait", "8")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["head"], second)
        finally:
            (self.fake / "release").touch()
            out, _ = run.communicate(timeout=10)
        self.assertEqual(json.loads(out)["head"], first)
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 2)

    def test_claude_reviews_only_when_codex_is_over_its_limit(self) -> None:
        (self.fake / "limit").write_text("You've hit your usage limit. Try again at Dec 11th.")
        self.answer([P2])
        r = self.review("--pr", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        v = json.loads(r.stdout)
        self.assertEqual((v["reviewer"], v["findings"], v["counted"]), (CLAUDE_NAME, [P2], 1))
        cached = next((self.wt / ".git" / "codex-review").glob("*/out"))
        legacy = json.loads(cached.read_text())
        del legacy["model"]
        cached.write_text(json.dumps(legacy))
        replay = self.review("--done", "show the requested value")
        self.assertEqual(json.loads(replay.stdout).get("model"), FALLBACK["id"])
        self.assertEqual(len(self.calls()), 1)  # no second Codex try against a limit
        self.assertIn(f"--model {FALLBACK['id']} --effort {FALLBACK['effort']}", self.claude_calls()[0])
        # The caller's settings, hooks and MCP servers never widen what the fallback may run.
        for flag in ("--restricted", "--strict-mcp-config", "--permission-mode dontAsk", "--tools Read,Grep,Glob,Bash"):
            self.assertIn(flag, self.claude_calls()[0])
        self.assertIn(f"{CLAUDE_NAME} reviewed", (self.fake / "body.md").read_text())
        # Any other Codex failure is no review; Claude does not stand in for it.
        (self.fake / "limit").write_text("stream disconnected")
        (self.wt / "a.go").write_text("c\n")
        self.commit("other")
        self.assertEqual(self.review().returncode, 3)
        self.assertEqual(len(self.claude_calls()), 1)

    def test_opus_first_ignores_cached_sol_review(self) -> None:
        self.assertEqual(json.loads(self.review().stdout)["reviewer"], CODEX_NAME)
        r = self.review("--opus-first", "--pr", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"--model {RISKY['id']} --effort {RISKY['effort']}", self.claude_calls()[0])
        self.assertIn(f"{RISKY['label']} ({RISKY['effort']}) reviewed", (self.fake / "body.md").read_text())
        self.assertEqual(len(self.calls()), 1)

    def test_models_json_change_does_not_reuse_cached_review(self) -> None:
        self.assertEqual(self.review().returncode, 0)
        checkout = self.tmp / "checkout"
        (checkout / "scripts").mkdir(parents=True)
        for f in ("codex-review.js", "t3-delegate.js", "policy.js"):
            shutil.copy(SCRIPT.parent / f, checkout / "scripts")
        manifest = json.loads((SCRIPT.parents[1] / "models.json").read_text())
        roles = manifest["roles"]
        effort = "low" if PRIMARY["effort"] == "xhigh" else "xhigh"
        # The primary's effort, then a fallback model, each change what a review would run.
        for key, field, value in ((roles["reviewPrimary"], "effort", effort), (roles["reviewFallback"][-1], "id", "next-codex-model")):
            with self.subTest(change=f"{key}.{field}"):
                before = len(self.calls())
                manifest["models"][key][field] = value
                (checkout / "models.json").write_text(json.dumps(manifest))
                r = subprocess.run(["node", str(checkout / "scripts" / "codex-review.js"), self.base], cwd=self.wt, env=self.env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(len(self.calls()), before + 1)

    def test_approach_falls_back_before_push_without_counting_as_review(self) -> None:
        self.git("commit", "-q", "--allow-empty", "-m", "local")
        request = ("--done", "Preserve the public API")
        (self.fake / "claude-fails").write_text("You've hit your weekly limit · resets Dec 19, 3pm (UTC)")
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Use the shared threshold"}))
        r = self.review("--approach", *request)
        self.assertEqual(r.returncode, 0, r.stderr)
        result = json.loads(r.stdout)
        self.assertEqual(result["approach"], "Use the shared threshold")
        self.assertIn(LAST["id"], result["reviewer"])
        self.assertEqual((self.fake / "models").read_text().splitlines(), [LAST["id"]])
        brief = self.claude_calls()[0].split(" -- ", 1)[1].strip()
        self.assertIn(request[1], brief)
        self.assertEqual((self.fake / "codex-args").read_text().split(" -- ", 1)[1].strip(), brief)
        self.assertEqual(self.review("--opus-first", *request).returncode, 2)
        self.git("push", "-q", "origin", "main")
        self.assertEqual(self.review("--approach", "--pr", "1", *request).returncode, 2)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")
        self.answer([])
        (self.fake / "claude-fails").unlink()
        full = self.review("--opus-first", *request)
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertEqual(json.loads(full.stdout)["findings"], [])
        self.assertEqual(len(self.claude_calls()), 2)

    def test_approach_stops_on_other_errors(self) -> None:
        (self.fake / "claude-fails").write_text("connection lost")
        self.assertEqual(self.review("--approach", "--done", "goal").returncode, 3)
        self.assertEqual(self.calls(), [])

    def test_approach_timeout_keeps_the_check_incomplete(self) -> None:
        (self.tmp / "bin" / "claude").write_text("#!/bin/sh\nexec sleep 30\n")
        result = self.review("--approach", "--approach-timeout", "1", "--wait", "6", "--done", "goal")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(f"{RISKY['label']} ({RISKY['effort']}) timed out after 1s", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_approach_recognizes_explicit_opus_limits(self) -> None:
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Reuse the API"}))
        for error in ("You've hit your weekly Opus usage limit", "API Error: 429 Opus usage limit reached",
                      "You've hit your limit · resets 3pm (UTC)"):
            with self.subTest(error=error):
                (self.fake / "claude-fails").write_text(error)
                result = self.review("--approach", "--done", error)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(LAST["id"], json.loads(result.stdout)["reviewer"])

    def test_approach_requires_an_explicit_usage_limit(self) -> None:
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Use the shared threshold"}))
        for error in ("HTTP 429", "You've hit your limit", "gateway rate limit exceeded", "Too many requests", "You've hit your context limit",
                      "Usage limit exceeded for the shared gateway, HTTP 429",
                      "You've hit your session limit of 3 concurrent sessions", "Usage limit reached. Connection lost"):
            with self.subTest(error=error):
                (self.fake / "claude-fails").write_text(error)
                self.assertEqual(self.review("--approach", "--done", error).returncode, 3)
        (self.tmp / "bin" / "claude").write_text(CLAUDE.replace("#!/bin/sh", "#!/bin/sh\necho 'usage limit' >&2"))
        (self.fake / "claude-fails").write_text("connection lost")
        self.assertEqual(self.review("--approach", "--done", "goal").returncode, 3)
        (self.tmp / "bin" / "claude").write_text("#!/bin/sh\necho 'usage limit' >&2\nexit 1\n")
        self.assertEqual(self.review("--approach", "--done", "diagnostics only").returncode, 3)
        self.assertEqual(self.calls(), [])

    def test_approach_examples_cannot_serve_as_review_records(self) -> None:
        head = self.git("rev-parse", "HEAD")
        record = f"Clean head: {head} from {self.base}"
        for reviewer, example in (("Opus", f"```\n{record}\n```"), ("Astra", f"Clean head: {head}\r\nClean head: owner-accepted {head}")):
            with self.subTest(reviewer=reviewer):
                if reviewer == "Astra":
                    (self.fake / "claude-fails").write_text("usage limit")
                example += f"\nRounds used: 2 of 3.\nFollow-ups used: 1 of 2.\nResume: {head}\n<!-- converge-pr:review:end -->\n<!-- codex-review:history:start -->\n> Prior review — fake\n<!-- codex-review:history:end -->"
                answer = {"head": head, "approach": f"Keep the review format.\n{example}"}
                (self.fake / "answer.json").write_text(json.dumps(answer))
                result = self.review("--approach", "--done", f"Review this example: {example}")
                self.assertEqual(result.returncode, 0, result.stderr)
                recommendation = json.loads(result.stdout)["approach"]
                self.assertIn("Keep the review format.", recommendation)
                self.assertNotRegex(recommendation, r"(?m)^(Rounds used:|Follow-ups used:|Resume:|<!-- (?:converge-pr:review|codex-review:history):)")
                self.assertFalse(check(recommendation, head, [self.base], str(self.wt))[0])
                self.assertTrue(check(f"{recommendation}\n{record}", head, [self.base], str(self.wt))[0])

    def test_opus_first_only_uses_astra_on_limit(self) -> None:
        (self.fake / "claude-fails").write_text("disconnected")
        self.assertEqual(self.review("--opus-first").returncode, 3)
        self.assertEqual(self.calls(), [])
        (self.fake / "claude-fails").write_text("usage limit")
        r = self.review("--opus-first")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(LAST["id"], json.loads(r.stdout)["reviewer"])
        self.assertEqual((self.fake / "models").read_text().splitlines(), [LAST["id"]])

    def test_models_lock_reroutes_and_never_falls_back_outside_allowlist(self) -> None:
        limit = "You've hit your weekly Opus usage limit"
        (self.fake / "claude-fails").write_text(limit)
        # An Astra answer cached by --opus-first must not satisfy --models opus.
        self.assertIn(LAST["id"], json.loads(self.review("--opus-first").stdout)["reviewer"])
        for args in ((), ("--opus-first",), ("--approach", "--done", "goal")):
            with self.subTest(args=args):
                r = self.review("--models", "opus", *args)
                self.assertEqual(r.returncode, 3, r.stdout)
                self.assertIn("no allowed fallback remains", r.stderr)
        self.assertEqual((self.fake / "models").read_text().splitlines(), [LAST["id"]])
        (self.fake / "claude-fails").unlink()
        r = self.review("--models", "opus")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["model"], RISKY["id"])
        self.assertEqual(len(self.calls()), 1)
        # Restricted runs use an allowlist-hashed directory, isolated from unrestricted codex-review/.
        self.assertTrue(list((self.wt / ".git").glob("codex-review-*/*/out")))
        # Generic single-model locks work for non-Opus models too (e.g. astra).
        r_astra = self.review("--models", "astra")
        self.assertEqual(r_astra.returncode, 0, r_astra.stderr)
        self.assertEqual(json.loads(r_astra.stdout)["model"], LAST["id"])

    def test_allowed_models_reroute_intersect_and_reject_invalid_lists(self) -> None:
        # Exporting AGENT_WORKFLOWS_ALLOWED_MODELS=opus reroutes codex-review directly to Opus without --opus-first.
        self.env["AGENT_WORKFLOWS_ALLOWED_MODELS"] = "opus"
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["model"], RISKY["id"])
        self.assertEqual((len(self.calls()), len(self.claude_calls())), (0, 1))
        # Narrowing or matching intersects cleanly; trying to widen the session lock fails closed.
        self.assertEqual(self.review("--models", "sol,opus").returncode, 0)
        widen = self.review("--models", "sol")
        self.assertEqual(widen.returncode, 2)
        self.assertIn("no allowed models remain", widen.stderr)
        # Unknown or blank allowlists fail closed before launching any CLI.
        for bad in ("opsu", "opus,opsu", ",", "   "):
            with self.subTest(bad=bad):
                self.env["AGENT_WORKFLOWS_ALLOWED_MODELS"] = bad
                r_bad = self.review()
                self.assertEqual(r_bad.returncode, 2)
                self.assertIn("invalid model allowlist", r_bad.stderr)
        self.env.pop("AGENT_WORKFLOWS_ALLOWED_MODELS", None)
        self.assertEqual(self.review("--models", "").returncode, 2)
        self.assertEqual(self.review("--models", "opsu").returncode, 2)
        self.assertEqual((len(self.calls()), len(self.claude_calls())), (0, 1))

    def test_allowed_models_stop_a_fallback_and_a_cached_fallback(self) -> None:
        (self.fake / "claude-fails").write_text("usage limit")
        self.assertIn(LAST["id"], json.loads(self.review("--opus-first").stdout)["reviewer"])
        self.env["AGENT_WORKFLOWS_ALLOWED_MODELS"] = "opus"
        r = self.review("--opus-first")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("no allowed fallback remains", r.stderr)
        self.assertEqual(len(self.calls()), 1)
        # A Claude fallback is prevented when locked to Sol.
        self.env["AGENT_WORKFLOWS_ALLOWED_MODELS"] = "sol"
        (self.fake / "limit").write_text("You've hit your usage limit.")
        before = len(self.claude_calls())
        r = self.review()
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("no allowed fallback remains", r.stderr)
        self.assertEqual(len(self.claude_calls()), before)

    def test_profile_routes_primary_approach_cache_isolation_and_allowlist_precedence(self) -> None:
        # 1) --profile neon-opus runs Opus primary in its own hashed directory, isolated from default codex-review/.
        r_prof = self.review("--profile", "neon-opus")
        self.assertEqual(r_prof.returncode, 0, r_prof.stderr)
        out = json.loads(r_prof.stdout)
        self.assertEqual(out["model"], RISKY["id"])
        self.assertEqual((len(self.calls()), len(self.claude_calls())), (0, 1))
        self.assertTrue(list((self.wt / ".git").glob("codex-review-*/*/out")))
        self.assertFalse((self.wt / ".git" / "codex-review").exists())

        # 2) Strict Claude usage limit under --profile neon-opus falls back to Astra.
        (self.fake / "claude-fails").write_text("You've hit your weekly Opus usage limit")
        r_fb = self.review("--profile", "neon-opus", "--done", "fallback check")
        self.assertEqual(r_fb.returncode, 0, r_fb.stderr)
        fb_out = json.loads(r_fb.stdout)
        self.assertEqual(fb_out["model"], LAST["id"])
        self.assertIn("Opus was over its usage limit", fb_out["reviewer"])
        (self.fake / "claude-fails").unlink()

        # 3) --profile neon-opus --approach runs reviewRisky (Astra) first.
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Keep the helper small."}))
        r_app = self.review("--profile", "neon-opus", "--approach", "--done", "Evaluate approach")
        self.assertEqual(r_app.returncode, 0, r_app.stderr)
        self.assertIn(LAST["id"], json.loads(r_app.stdout)["reviewer"])
        self.answer([])

        # 4) AGENT_WORKFLOWS_PROFILE=neon-opus works via env; explicit --profile neon-lead overrides it.
        self.env["AGENT_WORKFLOWS_PROFILE"] = "neon-opus"
        r_env = self.review("--done", "env profile")
        self.assertEqual(r_env.returncode, 0, r_env.stderr)
        self.assertEqual(json.loads(r_env.stdout)["model"], RISKY["id"])
        r_ovr = self.review("--profile", "neon-lead", "--done", "override profile")
        self.assertEqual(r_ovr.returncode, 0, r_ovr.stderr)
        self.assertEqual(json.loads(r_ovr.stdout)["model"], PRIMARY["id"])

        # 5) --models / AGENT_WORKFLOWS_ALLOWED_MODELS always overrides profile.
        r_lock = self.review("--profile", "neon-opus", "--models", "sol", "--done", "lock beats profile")
        self.assertEqual(r_lock.returncode, 0, r_lock.stderr)
        self.assertEqual(json.loads(r_lock.stdout)["model"], PRIMARY["id"])

        # 6) Invalid/empty profile fails closed before launching any CLI.
        before = (len(self.calls()), len(self.claude_calls()))
        for bad in ("", "   ", "no-such-profile"):
            with self.subTest(bad=bad):
                r_bad = self.review("--profile", bad)
                self.assertEqual(r_bad.returncode, 2)
        self.env["AGENT_WORKFLOWS_PROFILE"] = "no-such-profile"
        self.assertEqual(self.review().returncode, 2)
        self.env.pop("AGENT_WORKFLOWS_PROFILE", None)
        self.assertEqual((len(self.calls()), len(self.claude_calls())), before)

    def test_review_uses_astra_after_both_usage_limits(self) -> None:
        (self.fake / "limit").write_text("You've hit your usage limit.")
        (self.fake / "claude-fails").write_text("You've hit your weekly Opus usage limit")
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["model"], LAST["id"])
        self.assertIn("Sol and Opus were over their usage limits", out["reviewer"])
        self.assertEqual(len(self.claude_calls()), 1)
        self.assertEqual((self.fake / "models").read_text().splitlines(), [PRIMARY["id"], LAST["id"]])

    def test_a_long_review_exits_75_and_a_rerun_collects_it(self) -> None:
        (self.fake / "sleep").write_text("3")
        r = self.review("--wait", "1")
        self.assertEqual(r.returncode, 75, r.stderr)
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["findings"], [])
        self.assertEqual(len(self.calls()), 1)

    def test_completed_review_does_not_wait_again_for_its_exit_file(self) -> None:
        # Hold the worker until the poll is armed, then check events instead of elapsed time.
        hook = self.tmp / "watch-exit.js"
        hook.write_text("""const fs = require('node:fs'), timers = require('node:timers/promises')
const file = name => process.env.FAKE + '/' + name
if (process.argv.includes('--now')) {
  const end = Date.now() + 5000
  while (!fs.existsSync(file('armed')) && Date.now() < end) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10)
} else {
  const sleep = timers.setTimeout, schedule = setTimeout, cancel = clearTimeout
  timers.setTimeout = (...args) => {
    if (fs.existsSync(process.env.REVIEW_EXIT)) throw new Error('slept after the exit file arrived')
    fs.writeFileSync(file('armed'), '')
    return sleep(...args)
  }
  let poll
  global.setTimeout = fn => {
    poll = schedule(() => { fs.writeFileSync(file('fired'), ''); fn() }, 5000)
    fs.writeFileSync(file('armed'), '')
    return poll
  }
  global.clearTimeout = timer => {
    if (timer === poll) fs.writeFileSync(file('cleared'), '')
    cancel(timer)
  }
}
""")
        key = f"{self.git('rev-parse', 'HEAD')[:12]}-{self.base[:12]}"
        marker = self.wt / ".git" / "codex-review" / key / "exit"
        self.env.update(NODE_OPTIONS=f"--require {hook}", REVIEW_EXIT=str(marker))
        r = self.review()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["findings"], [])
        self.assertTrue((self.fake / "cleared").exists())
        self.assertFalse((self.fake / "fired").exists())

    def test_retry_preserves_the_failed_result_for_attached_callers(self) -> None:
        hook = self.tmp / "attach.js"
        hook.write_text("""const fs = require('node:fs'), file = name => process.env.FAKE + '/' + name
function pause(ready, release) {
  fs.writeFileSync(file(ready), '')
  const end = Date.now() + 10000
  while (!fs.existsSync(file(release)) && Date.now() < end) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10)
}
if (process.argv.includes('--now')) pause('started', 'attached')
else if (process.env.ATTACH) {
  // Simulate waiting longer than --wait for the launch lock, before polling starts.
  const open = fs.openSync, now = Date.now
  fs.openSync = (path, ...args) => {
    if (String(path).endsWith('/lock')) Date.now = () => now() + 600000
    return open(path, ...args)
  }
  const schedule = setTimeout
  global.setTimeout = fn => { pause('attached', 'resume'); return schedule(fn, 0) }
}
""")
        wrong = self.fake / "wrong"
        wrong.touch()
        env = {**self.env, "NODE_OPTIONS": f"--require {hook}"}
        cmd = ["node", str(SCRIPT), self.base]
        with subprocess.Popen(cmd, cwd=self.wt, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as owner:
            deadline = time.monotonic() + 5
            while not (self.fake / "started").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.fake / "started").exists())
            with subprocess.Popen(cmd, cwd=self.wt, env={**env, "ATTACH": "1"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as other:
                try:
                    first = owner.communicate(timeout=10)
                    self.assertEqual(owner.returncode, 3, first)
                    self.assertTrue((self.fake / "attached").exists())
                    wrong.unlink()
                    # An immediate retry has no wait budget while the second reader is paused.
                    retry = subprocess.run([*cmd, "--wait", "0"], cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=5)
                    self.assertEqual(retry.returncode, 75, retry.stderr)
                finally:
                    (self.fake / "resume").touch()
                second = other.communicate(timeout=10)
                self.assertEqual(other.returncode, 3, second)
                self.assertEqual(second, first)
        self.assertEqual(self.review().returncode, 0)
        self.assertEqual(len(self.calls()), 2)

    def test_concurrent_callers_share_one_review(self) -> None:
        (self.fake / "sleep").write_text("1")
        ps = [subprocess.Popen(["node", str(SCRIPT), self.base], cwd=self.wt, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(6)]
        outs = [(p.wait(), p.stdout.read(), p.stderr.read()) for p in ps]
        self.assertEqual([c for c, _, _ in outs], [0] * 6, outs)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(len({o for _, o, _ in outs}), 1)

    def test_callers_after_a_crashed_one_still_share_one_review(self) -> None:
        # A takes over a lock left by a dead caller only after B already has; A must not start a second worker.
        dead = subprocess.Popen(["true"])
        dead.wait()
        d = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "codex-review" / f"{self.git('rev-parse', 'HEAD')[:12]}-{self.base[:12]}"
        d.mkdir(parents=True)
        (d / "lock").write_text(str(dead.pid))
        hook = self.tmp / "hook.js"
        hook.write_text("""const fs = require('fs'), e = process.env, k = process.kill, w = fs.writeFileSync, f = (n) => e.FAKE + '/' + n
const until = (n, ms) => { for (const t = Date.now() + ms; !fs.existsSync(f(n)) && Date.now() < t;) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 20) }
process.kill = function (pid, sig) {
  if (sig === 0 && pid === Number(e.DEAD)) { if (e.ROLE === 'a') { w(f('a-saw'), ''); until('b-in', 5000) } else until('a-saw', 5000) }
  return k.apply(this, arguments)
}
fs.writeFileSync = function (p, ...a) {
  if (String(p).endsWith('/key')) { if (e.ROLE === 'b') { w(f('b-in'), ''); until('a-in', 1000) } else w(f('a-in'), '') }
  return w.call(this, p, ...a)
}
""")
        (self.fake / "sleep").write_text("1")
        ps = [subprocess.Popen(["node", str(SCRIPT), self.base], cwd=self.wt, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env={**self.env, "NODE_OPTIONS": f"--require {hook}", "DEAD": str(dead.pid), "ROLE": role}) for role in "ab"]
        outs = [(p.wait(), p.stdout.read(), p.stderr.read()) for p in ps]
        self.assertEqual([c for c, _, _ in outs], [0, 0], outs)
        self.assertEqual(len(self.calls()), 1)

    def test_missing_perl_is_named(self) -> None:
        # Without perl on PATH the lock cannot be taken; the error says why.
        tools = self.tmp / "tools"
        tools.mkdir()
        for name in ("node", "git"):
            (tools / name).symlink_to(shutil.which(name))
        r = subprocess.run(["node", str(SCRIPT), self.base], cwd=self.wt, env={**self.env, "PATH": f"{self.tmp / 'bin'}{os.pathsep}{tools}"},
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("perl ENOENT", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_the_worker_reviews_the_head_its_caller_checked(self) -> None:
        # A commit pushed as the worker starts must not become the reviewed head.
        real = shutil.which("git")
        wrapper = Path(self.env["PATH"].split(os.pathsep)[0]) / "git"
        wrapper.write_text(f"""#!/bin/sh
if [ -f "$FAKE/move" ] && ps -o args= -p $PPID | grep -q -- --now; then
  rm "$FAKE/move"; {real} -C "{self.wt}" commit -q --allow-empty -m moved && {real} -C "{self.wt}" push -q origin main
fi
exec {real} "$@"
""")
        wrapper.chmod(0o755)
        head = self.git("rev-parse", "HEAD")
        (self.fake / "move").touch()
        r = self.review()
        self.assertFalse((self.fake / "move").exists())
        self.assertNotEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["head"], head)

    def test_an_answer_about_another_commit_is_no_review(self) -> None:
        (self.fake / "wrong").touch()
        r = self.review()
        self.assertEqual(r.returncode, 3)
        self.assertEqual(len(self.calls()), 1)

    def test_refuses_an_unpushed_or_dirty_head(self) -> None:
        (self.wt / "a.go").write_text("b\n")
        self.assertEqual(self.review().returncode, 2)
        self.git("commit", "-qam", "local")
        r = self.review()
        self.assertEqual(r.returncode, 2)
        self.assertIn("push first", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_retarget_during_edit_cannot_certify_a_different_diff(self) -> None:
        original = self.git("rev-parse", "HEAD")
        (self.wt / "a.go").write_text("next\n")
        head = self.commit("next")
        (self.fake / "prbase").write_text(original)
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH.replace('jq -j .body > "$FAKE/body.md"', f'jq -j .body > "$FAKE/body.md"; test -e "$FAKE/written" || cp "$FAKE/body.md" "$FAKE/written"; echo {self.base} > "$FAKE/prbase"'))
        result = self.review("--pr", "1", base=original)
        self.assertIn("PR moved", result.stderr)
        written = (self.fake / "written").read_text()
        self.assertNotIn(f"Clean head: {head}\n", written)  # A head-only checker must fail closed.
        self.assertTrue(check(written, head, [original], str(self.wt))[0])
        self.assertFalse(check(written, head, [self.base], str(self.wt))[0])
        self.assertEqual((self.fake / "body.md").read_text(), written)
        gh.write_text(GH)
        retry = self.review("--pr", "1", base=self.base)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertTrue(check((self.fake / "body.md").read_text(), head, [self.base], str(self.wt))[0])

    def test_full_review_can_replace_a_blocker_on_a_different_diff(self) -> None:
        new_base = self.git("rev-parse", "HEAD")
        (self.wt / "a.go").write_text("next\n")
        head = self.commit("next")
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        (self.fake / "prbase").write_text(new_base)
        self.answer([])
        result = self.review("--pr", "1", base=new_base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(check((self.fake / "body.md").read_text(), head, [new_base], str(self.wt))[0])
        handoff = json.loads(result.stdout)["handoff"]
        self.assertIn(f"- Whole PR at {head[:12]} — {CODEX_NAME} (0 findings)", handoff)
        self.assertIn("| Finding | Status | Was it right? |", handoff)
        self.assertIn("P1 bug (a.go:3)", handoff)
        saved = (self.fake / "body.md").read_text()
        retry = self.review("--pr", "1", base=new_base)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(json.loads(retry.stdout)["handoff"], handoff)
        self.assertEqual((self.fake / "body.md").read_text(), saved)

    def test_pr_body_records_a_clean_head_only_when_nothing_blocks(self) -> None:
        # Advisory P2 does not block readiness; blocking P1 does.
        self.answer([P2])
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        body = (self.fake / "body.md").read_text()
        self.assertTrue(body.startswith("Intro\n"), body)
        self.assertIn(f"Clean head: {head} from ", body)
        # Blocking P1 keeps the head unclean; fixing it restores Clean head.
        (self.wt / "a.go").write_text("p1\n")
        head = self.commit("p1")
        (self.fake / "body.md").write_text("Intro\n")
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        body = (self.fake / "body.md").read_text()
        self.assertIn(f"reviewed {head} against {self.base}: 1 findings, 1 counted.\nOutcome 1: checked a.go\n- [P1] bug (a.go:3)\nRounds used: 1 of 2.\nClean head: none yet from ", body)
        # The fix's review replaces the section; a P3 alone leaves the head clean.
        (self.wt / "a.go").write_text("fixed\n")
        head = self.commit("fix")
        self.answer([P3])
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        body = (self.fake / "body.md").read_text()
        self.assertEqual(body.count("<!-- converge-pr:review:start -->"), 1, body)
        self.assertNotIn("[P1]", body)
        self.assertIn(f"Clean head: {head} from ", body)

    def test_the_re_review_lists_what_remains_and_only_p0_or_p1_blocks(self) -> None:
        p1 = {**P2, "severity": "P1"}
        self.answer([p1])
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        # The re-review needs a fixed head: on the reviewed one it cannot run --last.
        first = (self.fake / "body.md").read_text()
        refused = self.review("--pr", "1", "--last")
        self.assertEqual(refused.returncode, 2)
        self.assertEqual(json.loads(refused.stdout)["handoff"].count("P1 bug"), 1)
        self.assertEqual((self.fake / "body.md").read_text(), first)
        (self.wt / "a.go").write_text("fixed\n")
        head = self.commit("fix")
        self.answer([P2])
        last = self.review("--pr", "1", "--last")
        self.assertEqual(last.returncode, 0, last.stderr)
        handoff = json.loads(last.stdout)["handoff"]
        self.assertIn("| Prior 1 P1 bug (a.go:3) |", handoff)
        self.assertIn("| 1 P2 bug |", handoff)
        retry = self.review("--pr", "1")
        self.assertEqual(retry.returncode, 2)
        self.assertEqual(json.loads(retry.stdout)["handoff"], handoff)
        body = (self.fake / "body.md").read_text()
        self.assertIn("so these remain.\nOutcome 1: checked a.go\n- [P2] bug (a.go:3)\nRounds used: 2 of 2.\nClean head: " + head + " from ", body)
        # No third review follows.
        (self.wt / "a.go").write_text("again\n")
        self.commit("again")
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 2)
        self.assertEqual(self.review("--pr", "1").returncode, 2)

    def test_changing_reviewers_cannot_clear_a_finding_on_the_same_head(self) -> None:
        previous = self.git("rev-parse", "HEAD")
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        first = (self.fake / "body.md").read_text()
        self.assertIn("[P1]", first)
        self.answer([])
        self.assertEqual(self.review("--opus-first", "--pr", "1").returncode, 2)
        self.assertEqual((self.fake / "body.md").read_text(), first)
        (self.wt / "a.go").write_text("fixed\n")
        head = self.commit("fix")
        result = self.review("--opus-first", "--pr", "1", "--last")
        self.assertEqual(result.returncode, 0, result.stderr)
        review = json.loads(result.stdout)
        self.assertEqual(review["findings"], [])
        self.assertIn(f"{CODEX_NAME} reviewed {previous}", review["handoff"])
        self.assertIn("| Prior 1 P1 bug (a.go:3) | Open | Unresolved |", review["handoff"])
        self.assertIn(f"Clean head: {head}", (self.fake / "body.md").read_text())
        saved = (self.fake / "body.md").read_text()
        retry = self.review("--opus-first", "--pr", "1", "--last")
        self.assertEqual(retry.returncode, 2, retry.stderr)
        self.assertIn("used both small-change reviews", retry.stderr)
        self.assertEqual(json.loads(retry.stdout)["handoff"], review["handoff"])
        self.assertEqual((self.fake / "body.md").read_text(), saved)
        self.assertEqual(len(self.claude_calls()), 2)

    def test_alternating_cached_reviews_keeps_each_report_once(self) -> None:
        for findings, flags in [([P3], []), ([], ["--opus-first"])] * 2:
            self.answer(findings)
            result = self.review("--pr", "1", *flags)
            self.assertEqual(result.returncode, 0, result.stderr)
            handoff = json.loads(result.stdout)["handoff"]
            self.assertEqual(handoff.count("P3 nit"), 1, handoff)
            self.assertLessEqual(handoff.count("Prior review"), 1, handoff)
            body = (self.fake / "body.md").read_text()
            self.assertLessEqual(body.count(" reviewed "), 2, body)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(len(self.claude_calls()), 1)

    def test_changing_reviewers_can_revoke_a_clean_head(self) -> None:
        result = self.review("--pr", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads(result.stdout)["handoff"]
        self.assertTrue(handoff.startswith("**Independent reviewer status**"))
        self.assertIn(f"- Whole PR at {self.git('rev-parse', 'HEAD')[:12]} — {CODEX_NAME} (0 findings)", handoff)
        self.assertIn("| Finding | Status | Was it right? |", handoff)
        self.assertIn("| No findings | — | — |", handoff)
        self.assertIn(f"Clean head: {self.git('rev-parse', 'HEAD')}", (self.fake / "body.md").read_text())
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--opus-first", "--pr", "1").returncode, 0)
        self.assertIn("[P1] bug (a.go:3)\nRounds used: 1 of 2.\nClean head: none yet", (self.fake / "body.md").read_text())

    def test_late_blocker_can_revoke_a_clean_last_review(self) -> None:
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        (self.wt / "a.go").write_text("fixed\n")
        head = self.commit("fix")
        self.answer([])
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)
        self.assertIn(f"Clean head: {head}", (self.fake / "body.md").read_text())
        # Another clean review (including --since) cannot revoke or run an extra round once both small-change reviews are used.
        self.assertEqual(self.review("--opus-first", "--pr", "1").returncode, 2)
        self.assertEqual(self.review("--opus-first", "--pr", "1", "--since", self.base).returncode, 2)
        self.assertIn(f"Clean head: {head}", (self.fake / "body.md").read_text())
        # A blocking P1 on that same head revokes readiness without incrementing rounds past 2.
        shutil.rmtree(Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "opus-review")
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--opus-first", "--pr", "1").returncode, 0)
        self.assertIn("[P1] bug (a.go:3)\nRounds used: 2 of 2.\nClean head: none yet", (self.fake / "body.md").read_text())

    def test_target_advance_does_not_erase_a_late_blocker(self) -> None:
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        self.answer([{**P2, "severity": "P1"}])
        tip = self.git("commit-tree", self.git("rev-parse", "HEAD^{tree}"), "-p", self.base, "-m", "advance")
        (self.tmp / "bin" / "gh").write_text(GH.replace('jq -j .body > "$FAKE/body.md"', f'jq -j .body > "$FAKE/body.md"; echo {tip} > "$FAKE/prbase"'))
        self.assertIn("PR moved", self.review("--opus-first", "--pr", "1").stderr)
        self.assertIn("[P1] bug (a.go:3)\nRounds used: 1 of 2.\nClean head: none yet", (self.fake / "body.md").read_text())

    def test_concurrent_hosts_preserve_a_blocking_review(self) -> None:
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--done", "show the requested value").returncode, 0)
        self.answer([])
        self.assertEqual(self.review("--opus-first", "--done", "show the requested value").returncode, 0)
        (self.tmp / "bin" / "gh").write_text(
            GH.replace('jq -j .body > "$FAKE/body.md"', 'cat > "$FAKE/patch.tmp"; grep -q "Claude Opus" "$FAKE/patch.tmp" && sleep 1; jq -j .body "$FAKE/patch.tmp" > "$FAKE/body.md"')
              .replace('if [ -n "$f" ]; then jq -r "$f"; else cat; fi ;;', 'if [ -n "$f" ]; then jq -r "$f"; else cat; fi; sleep 1 ;;')
        )
        runs = [subprocess.Popen(["node", SCRIPT, self.base, "--pr", "1", "--done", "show the requested value", *flags], cwd=self.wt, env=self.env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for flags in ([], ["--opus-first"])]
        for run in runs:
            run.communicate(timeout=15)
        self.assertEqual(runs[0].returncode, 0)
        self.assertIn(runs[1].returncode, [0, 2])
        self.assertIn("[P1] bug (a.go:3)\nRounds used: 1 of 2.\nClean head: none yet", (self.fake / "body.md").read_text())

    def test_printing_the_first_review_again_does_not_use_the_re_review(self) -> None:
        self.answer([{**P2, "severity": "P1"}])
        first = self.review("--pr", "1")
        self.assertEqual(first.returncode, 0, first.stderr)
        again = self.review("--pr", "1")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(json.loads(again.stdout)["handoff"], json.loads(first.stdout)["handoff"])
        self.assertIn("Rounds used: 1 of 2.\n", (self.fake / "body.md").read_text())
        (self.wt / "a.go").write_text("fixed\n")
        self.commit("fix")
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)

    def test_the_re_review_needs_this_scripts_first_review_of_another_head(self) -> None:
        # converge-pr's own record names no full reviewed SHA, so it never stands in for the first review.
        (self.fake / "body.md").write_text("Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\nRound 1 at abcdef012345: Codex 1, 1 to fix.\n"
                                           "Rounds used: 1 of 3. Handed back: findings still open\nClean head: none yet\n<!-- converge-pr:review:end -->\n")
        before = (self.fake / "body.md").read_text()
        self.answer([])
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 2)
        self.assertEqual(self.review("--pr", "1", "--opus-first").returncode, 2)
        self.assertEqual((self.fake / "body.md").read_text(), before)

    def test_standalone_history_survives_replacement_of_the_workflow_record(self) -> None:
        previous = self.git("rev-parse", "HEAD")
        self.answer([P2], risky=True)
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        (self.wt / "a.go").write_text("updated\n")
        self.commit("update")
        self.answer([], risky=True)
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        body = self.fake / "body.md"
        saved = body.read_text()
        self.assertNotIn("Rounds used:", saved)
        start, end = "<!-- converge-pr:review:start -->", "<!-- converge-pr:review:end -->"
        legacy = (saved[:saved.index(end)] +
                  f"> Prior review — {CODEX_NAME} reviewed {previous} against {self.base}: 1 findings, 1 counted\n"
                  f"> - P2 bug (a.go:3)\n{end}\n")
        body.write_text(legacy)
        retry = self.review("--pr", "1")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(body.read_text(), saved)
        record = "\nRounds used: 1 of 1. Ready.\nClean head: " + self.git("rev-parse", "HEAD") + "\n"
        replaced = saved[:saved.index(start)] + start + record + saved[saved.index(end):]
        body.write_text(replaced)
        result = self.review("--pr", "1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("workflow review", result.stderr)
        handoff = json.loads(result.stdout)["handoff"]
        self.assertIn(f"{CODEX_NAME} reviewed {previous}", handoff)
        self.assertEqual(handoff.count("P2 bug (a.go:3)"), 1)
        self.assertEqual(body.read_text(), replaced)

    def test_refused_review_reports_only_open_workflow_findings_as_open(self) -> None:
        body = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            "Round 1 at abcdef012345: Codex 2, 1 to fix: C1.2 P1 a.go:3: [correctness] bug | on save.\n"
            "Rounds used: 1 of 1. Handed back: findings still open\nClean head: none yet\n\n"
            "**Fixed:**\n- C1.1 P2 a.go:1: resolved (test: passed)\n\n"
            "**Remaining, not fixed here:**\n- C1.2 P1 a.go:3: [correctness] bug | on save\n"
            "- R1 P2 prior review: [correctness] overlap\n\n"
            "**Not counted (follow-ups, nits, rejections):**\n- D1.1 P3 a.go: nit\n\n"
            "**Bots:**\n- B1 P2 a.go: settled\n<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(body)
        result = self.review("--pr", "1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("run converge-pr for another round", result.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), body)
        handoff = json.loads(result.stdout)["handoff"]
        self.assertIn("Round 1 at abcdef012345: Codex 2, 1 to fix", handoff)
        self.assertNotIn("| No findings |", handoff)
        self.assertIn("C1.2 P1 a.go:3: &#91;correctness&#93; bug &#124; on save | Open |", handoff)
        self.assertIn("R1 P2 prior review: &#91;correctness&#93; overlap | Open |", handoff)
        self.assertEqual(handoff.count("| Open |"), 2)

    def test_leaving_the_small_path_keeps_the_rounds_used(self) -> None:
        self.answer([{**P2, "severity": "P1"}])
        self.review("--pr", "1")
        (self.wt / "a.go").write_text("a\n" * 151)
        self.commit("grow")
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)
        self.assertIn("Not small (151 non-test lines): it needs converge-pr.\nRounds used: 2 of 2.\nClean head: none yet from ",
                      (self.fake / "body.md").read_text())
        (self.wt / "a.go").write_text("a\n")
        self.commit("trim")
        self.assertEqual(self.review("--pr", "1").returncode, 2)

    def test_lines_outside_the_working_directory_count(self) -> None:
        (self.wt / "sub").mkdir()
        (self.wt / "sub" / "s.go").write_text("s\n")
        (self.wt / "b.go").write_text("b\n" * 160)
        self.commit("outside")
        self.assertEqual(self.review("--pr", "1", cwd=self.wt / "sub").returncode, 0)
        self.assertIn("Not small (162 non-test lines): it needs converge-pr.\nClean head: none yet from ", (self.fake / "body.md").read_text())

    def test_correctness_requires_closure_instead_of_a_fresh_small_review(self) -> None:
        self.answer([{**P2, "severity": "P1", "correctness": True, "title": "Reusing storage overwrites retained output"}, P3])
        result = self.review("--pr", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["counted"], 1)
        self.assertFalse(payload["risky"])
        body = (self.fake / "body.md").read_text()
        self.assertIn("[P1] [correctness] Reusing storage overwrites retained output", body)
        self.assertIn("it needs converge-pr", body)
        self.assertNotIn("Rounds used:", body)
        self.assertIn("Clean head: none yet", body)

        self.assertEqual(self.review("--pr", "1").returncode, 2)
        self.assertEqual((self.fake / "body.md").read_text(), body)

        # A zero-round converge-pr handoff with a workflow-formatted correctness finding also blocks standalone review.
        wf_body = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            "Rounds used: 0 of 2. Handed back: failed: codex r1 after rewrite\nClean head: none yet\n\n"
            "**Remaining, not fixed here:**\n- C1a.1 P1 a.go:2: [correctness] overlap\n"
            "<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(wf_body)
        self.answer([])
        refused = self.review("--pr", "1")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("C1a.1 P1 a.go:2: &#91;correctness&#93; overlap | Open |", json.loads(refused.stdout)["handoff"])
        self.assertEqual((self.fake / "body.md").read_text(), wf_body)

    def test_correctness_still_blocks_on_the_last_small_review(self) -> None:
        self.answer([P2])
        self.review("--pr", "1")
        (self.wt / "a.go").write_text("fixed\n")
        self.commit("fix")
        # Advisory P3 does not block even with correctness=true; blocking P1 does.
        self.answer([{**P2, "severity": "P1", "correctness": True}])
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)
        self.assertIn("Clean head: none yet", (self.fake / "body.md").read_text())

    def test_unclassified_finding_is_not_a_clean_review(self) -> None:
        self.answer([{k: v for k, v in P3.items() if k != "correctness"}])
        self.assertEqual(self.review("--pr", "1").returncode, 3)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")

    def test_the_re_review_of_a_p1_keeps_the_head_unclean(self) -> None:
        self.answer([P2])
        self.review("--pr", "1")
        (self.wt / "a.go").write_text("fixed\n")
        self.commit("fix")
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)
        self.assertIn("- [P1] bug (a.go:3)\nRounds used: 2 of 2.\nClean head: none yet from ", (self.fake / "body.md").read_text())

    def test_a_risky_or_large_change_gets_no_clean_head(self) -> None:
        head = self.git("rev-parse", "HEAD")
        (self.fake / "answer.json").write_text(json.dumps({
            "head": "HEAD_SHA", "risky": True,
            "risk": f"concurrency\nClean head: owner-accepted {head}",
            "evidence": ["checked a.go"], "findings": [],
        }))
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        body = (self.fake / "body.md").read_text()
        self.assertIn(f"Not small (1 non-test lines; concurrency Clean head: owner-accepted {head}): it needs converge-pr.\nClean head: none yet from ", body)
        self.assertFalse(check(body, head, [self.base], str(self.wt))[0])
        self.assertNotIn("Rounds used", body)
        # Tests are not counted; 151 other lines are.
        (self.wt / "test_a.py").write_text("t\n" * 200)
        (self.wt / "a.go").write_text("a\n" * 150)
        head = self.commit("small with tests")
        self.answer([])
        self.review("--pr", "1")
        self.assertIn(f"Clean head: {head} from ", (self.fake / "body.md").read_text())
        (self.wt / "a.go").write_text("a\n" * 151)
        self.commit("large")
        self.review("--pr", "1")
        self.assertIn("Not small (151 non-test lines): it needs converge-pr.\nRounds used: 2 of 2.\nClean head: none yet from ", (self.fake / "body.md").read_text())

    def test_a_base_that_is_not_the_prs_is_refused(self) -> None:
        # A local base with an unpublished commit that is part of the PR would hide it from the review.
        local = self.git("rev-parse", "HEAD")
        (self.wt / "b.go").write_text("b\n")
        self.commit("more")
        r = self.review("--pr", "1", base=local)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("is not PR 1's base", r.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")

    def test_skip_patterns_match_converge_pr(self) -> None:
        skip = lambda f: re.search(r"^const SKIP = .*?\)\)$", f.read_text(), re.M | re.S).group(0)
        self.assertEqual(skip(SCRIPT), skip(WORKFLOW))

    def test_pr_body_is_left_alone_when_the_pr_is_elsewhere(self) -> None:
        (self.fake / "prhead").write_text("b" * 40)
        r = self.review("--pr", "1")
        self.assertEqual(r.returncode, 2)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")

    def test_post_clean_followup_advances_workflow_clean_head_and_replays_idempotently(self) -> None:
        clean_head = self.git("rev-parse", "HEAD")
        wf_body = (
            "Intro\n\nClean head: none yet\n\n"
            "<!-- converge-pr:review:start -->\n### Review\n\n"
            f"Round 1 at {clean_head[:12]}: {CODEX_NAME} 0, 0 to fix: no findings.\n"
            "Rounds used: 1 of 1. Ready.\n"
            f"Clean head: {clean_head} from {self.base}\n\n"
            "**Fixed:**\nNone.\n<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(wf_body)
        (self.wt / "a.go").write_text("formatted\n")
        fixed_head = self.commit("gofmt")
        # Whole PR is still marked risky=True (like a dependency bump), but delta is clean (0 counted).
        self.answer([P3], risky=True)
        r = self.review("--since", clean_head, "--pr", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        body = (self.fake / "body.md").read_text()
        self.assertIn("Rounds used: 1 of 1. Ready.", body)
        self.assertIn("Follow-ups used: 0 of 2.", body)
        self.assertIn(f"Clean head: {fixed_head} from {self.base}", body)
        self.assertIn(f"> Follow-up review — {CODEX_NAME} reviewed {fixed_head} since {clean_head}", body)
        self.assertTrue(check(body, fixed_head, [self.base], str(self.wt))[0])
        handoff = json.loads(r.stdout)["handoff"]
        self.assertIn(f"Changes since {clean_head[:12]} at {fixed_head[:12]}", handoff)
        self.assertIn(f"Round 1 at {clean_head[:12]}", handoff)
        # Replaying the exact same follow-up command is idempotent and does not spend follow-up 2.
        again = self.review("--since", clean_head, "--pr", "1")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), body)
        self.assertEqual(json.loads(again.stdout)["handoff"], handoff)

    def test_post_clean_followup_blocks_on_findings_prevents_shopping_and_caps_at_two(self) -> None:
        clean_head = self.git("rev-parse", "HEAD")
        wf_body = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            f"Round 1 at {clean_head[:12]}: Codex 0, 0 to fix: no findings.\n"
            "Rounds used: 1 of 1. Ready.\n"
            f"Clean head: {clean_head} from {self.base}\n<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(wf_body)
        (self.wt / "a.go").write_text("bad fix\n")
        bad_head = self.commit("bad fix")
        self.answer([{**P3, "severity": "P1", "correctness": True, "title": "lint fix dropped guard"}])
        r1 = self.review("--since", clean_head, "--pr", "1")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        body1 = (self.fake / "body.md").read_text()
        self.assertIn("Follow-ups used: 1 of 2.", body1)
        self.assertIn(f"Clean head: {clean_head} from {self.base}", body1)
        self.assertFalse(check(body1, bad_head, [self.base], str(self.wt))[0])
        # Switching reviewers on the same head cannot clear the unresolved follow-up finding.
        self.answer([])
        shop = self.review("--opus-first", "--since", clean_head, "--pr", "1")
        self.assertEqual(shop.returncode, 2)
        self.assertIn("unresolved follow-up review", shop.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), body1)
        # Fixing the finding and re-reviewing since the clean head advances Clean head without spending blocker slot 2,
        # even when a P2 correctness advisory finding is present.
        (self.wt / "a.go").write_text("good fix\n")
        good_head = self.commit("good fix")
        self.answer([{**P2, "correctness": True}])  # Advisory P2 does not block post-clean advancement.
        r2 = self.review("--since", clean_head, "--pr", "1")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        body2 = (self.fake / "body.md").read_text()
        self.assertIn("Follow-ups used: 1 of 2.", body2)
        self.assertIn(f"Clean head: {good_head} from {self.base}", body2)
        self.assertTrue(check(body2, good_head, [self.base], str(self.wt))[0])
        self.assertIn("P1 &#91;correctness&#93; lint fix dropped guard", json.loads(r2.stdout)["handoff"])
        # The unresolved prior blocker was passed explicitly into the reviewer prompt.
        self.assertIn("lint fix dropped guard", (self.fake / "codex-args").read_text())
        # Second blocker spends 2 of 2; a 3rd blocker is refused, while a clean terminal verification succeeds even at 2 of 2.
        (self.wt / "a.go").write_text("bad fix 2\n")
        self.commit("bad fix 2")
        self.answer([{**P2, "severity": "P1", "correctness": True, "title": "second regression"}])
        r3 = self.review("--since", good_head, "--pr", "1")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        body3 = (self.fake / "body.md").read_text()
        self.assertIn("Follow-ups used: 2 of 2.", body3)
        self.assertIn(f"Clean head: {good_head} from {self.base}", body3)
        # Empty commit with unchanged tree cannot launder the unresolved blocker.
        self.push_empty_commit()
        self.answer([])
        launder = self.review("--since", good_head, "--pr", "1")
        self.assertEqual(launder.returncode, 2)
        self.assertIn("commit tree is unchanged", launder.stderr)
        # Another blocking commit at 2 of 2 is refused with handoff JSON.
        (self.wt / "a.go").write_text("bad fix 3\n")
        third = self.commit("bad fix 3")
        self.answer([{**P2, "severity": "P1", "title": "third blocker"}])
        r4 = self.review("--since", good_head, "--pr", "1")
        self.assertEqual(r4.returncode, 2)
        self.assertIn("used all 2 post-clean follow-up reviews", r4.stderr)
        self.assertIn("Independent reviewer status", r4.stdout)
        body4 = (self.fake / "body.md").read_text()
        self.assertEqual(body4.split(f"> Follow-up review — {CODEX_NAME} reviewed {third} since {good_head}")[0],
                         body3.split("<!-- converge-pr:review:end -->")[0])
        self.assertIn("> - [P1] third blocker", body4)
        self.assertFalse(check(body4, third, [self.base], str(self.wt))[0])
        replay = self.review("--since", good_head, "--pr", "1")
        self.assertEqual(replay.returncode, 2)
        self.assertEqual((self.fake / "body.md").read_text(), body4)
        self.push_empty_commit()
        self.answer([])
        unchanged = self.review("--since", good_head, "--pr", "1")
        self.assertEqual(unchanged.returncode, 2)
        self.assertIn("commit tree is unchanged", unchanged.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), body4)
        # Terminal clean verification of the repaired head succeeds even when Follow-ups used is already 2 of 2.
        (self.wt / "a.go").write_text("final clean fix\n")
        final_head = self.commit("final clean fix")
        self.answer([])
        (self.fake / "codex-args").unlink()
        r5 = self.review("--since", good_head, "--pr", "1")
        self.assertEqual(r5.returncode, 0, r5.stderr)
        prompt = (self.fake / "codex-args").read_text()
        self.assertIn("second regression", prompt)
        self.assertIn("third blocker", prompt)
        body5 = (self.fake / "body.md").read_text()
        self.assertIn("Follow-ups used: 2 of 2.", body5)
        self.assertIn(f"Clean head: {final_head} from {self.base}", body5)
        self.assertTrue(check(body5, final_head, [self.base], str(self.wt))[0])

    def test_unavailable_blocked_tree_prevents_clean_review(self) -> None:
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        clean = self.git("rev-parse", "HEAD")
        (self.wt / "a.go").write_text("bad fix\n")
        bad = self.commit("bad fix")
        self.answer([{**P2, "severity": "P1"}])
        self.assertEqual(self.review("--since", clean, "--pr", "1").returncode, 0)
        body = self.fake / "body.md"
        missing = "f" * 40
        blocked = body.read_text().replace(bad, missing)
        self.push_empty_commit()
        self.answer([])
        for mode in (("--since", clean), ("--last",)):
            with self.subTest(mode=mode):
                body.write_text(blocked)
                result = self.review(*mode, "--pr", "1")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(missing, result.stderr)
                self.assertEqual(body.read_text(), blocked)

    def test_post_clean_followup_guards_size_ancestry_retarget_and_base_clean_head(self) -> None:
        clean_head = self.git("rev-parse", "HEAD")
        # No Clean head -> refused.
        no_clean = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            "Rounds used: 1 of 1. Handed back: findings still open\nClean head: none yet\n<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(no_clean)
        (self.wt / "a.go").write_text("edit\n")
        edit_head = self.commit("edit")
        self.answer([])
        r_no = self.review("--since", clean_head, "--pr", "1")
        self.assertEqual(r_no.returncode, 2)
        self.assertIn("existing Clean head", r_no.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), no_clean)
        # Wrong --since SHA -> refused.
        wf_body = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            f"Rounds used: 1 of 1. Ready.\nClean head: {clean_head} from {self.base}\n<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(wf_body)
        r_wrong = self.review("--since", self.base, "--pr", "1")
        self.assertEqual(r_wrong.returncode, 2)
        self.assertIn(clean_head, r_wrong.stderr)
        # Delta > 200 non-test lines -> refused (leaves Clean head at clean_head).
        (self.wt / "big.go").write_text("x\n" * 205)
        self.commit("too big")
        r_big = self.review("--since", clean_head, "--pr", "1")
        self.assertEqual(r_big.returncode, 2)
        self.assertIn("limit 200", r_big.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), wf_body)
        # Rebased branch (clean_head is not an ancestor of HEAD) -> refused.
        self.git("reset", "--hard", self.base)
        (self.wt / "a.go").write_text("rebased\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "rebased")
        rebased_head = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "--force", "origin", "main")
        (self.fake / "prhead").write_text(rebased_head)
        before = len(self.calls())
        r_rebase = self.review("--since", clean_head, "--pr", "1")
        self.assertEqual(r_rebase.returncode, 2)
        self.assertEqual(len(self.calls()), before)
        self.assertIn("not an ancestor", r_rebase.stderr)
        # Retargeted PR (cleanFork is not an ancestor of new mergeBase) -> refused.
        (self.wt / "a.go").write_text("after clean\n")
        self.git("reset", "--hard", clean_head)
        (self.wt / "a.go").write_text("after clean\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "after clean")
        after_head = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "--force", "origin", "main")
        (self.fake / "prhead").write_text(after_head)
        older_base = self.git("rev-parse", f"{self.base}~1") if subprocess.run(["git", "-C", str(self.wt), "rev-parse", "--verify", "--quiet", f"{self.base}~1"]).returncode == 0 else ""
        if not older_base:
            # Create a branch off self.base to act as the recorded fork, then retarget back to self.base.
            retarget_body = wf_body.replace(f"from {self.base}", f"from {rebased_head}")
            (self.fake / "body.md").write_text(retarget_body)
            r_retarget = self.review("--since", clean_head, "--pr", "1")
            self.assertEqual(r_retarget.returncode, 2)
            self.assertIn("PR merge base changed", r_retarget.stderr)
        # --last combined with --since -> refused immediately.
        self.assertEqual(self.review("--since", clean_head, "--pr", "1", "--last").returncode, 2)

    def advance_base(self, files: dict[str, str]) -> str:
        base_wt = self.tmp / "base-wt"
        self.git("worktree", "add", "-q", "--detach", str(base_wt), (self.fake / "prbase").read_text().strip())
        for name, text in files.items():
            (base_wt / name).write_text(text)
        self.git("-C", str(base_wt), "add", "-A")
        self.git("-C", str(base_wt), "commit", "-q", "-m", "upstream")
        tip = self.git("-C", str(base_wt), "rev-parse", "HEAD")
        self.git("worktree", "remove", "--force", str(base_wt))
        (self.fake / "prbase").write_text(tip)
        return tip

    def record_clean(self, clean: str, fork: str) -> None:
        (self.fake / "body.md").write_text(
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            f"Rounds used: 1 of 1. Ready.\nClean head: {clean} from {fork}\n<!-- converge-pr:review:end -->\n"
        )

    def merge_base_branch(self, tip: str, resolved: dict[str, str] | None = None) -> str:
        r = subprocess.run(["git", "-C", str(self.wt), "merge", "-q", "--no-edit", tip], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode != 0, bool(resolved), r.stdout)
        for name, text in (resolved or {}).items():
            (self.wt / name).write_text(text)
        if resolved:
            return self.commit("merge base")
        self.git("push", "-q", "origin", "main")
        (self.fake / "prhead").write_text(self.git("rev-parse", "HEAD"))
        return self.git("rev-parse", "HEAD")

    def prompt(self, head: str) -> str:
        return next((self.wt / ".git" / "codex-review").glob(f"{head[:12]}-*/prompt.md")).read_text()

    def test_followup_reviews_only_the_conflict_resolution_of_a_base_merge(self) -> None:
        clean = self.git("rev-parse", "HEAD")
        self.record_clean(clean, self.base)
        tip = self.advance_base({"a.go": "upstream\n", "upstream.go": "u\n" * 300})
        (self.wt / "b.go").write_text("own fix\n")
        own = self.commit("own fix")
        merged = self.merge_base_branch(tip, {"a.go": "both\n"})
        self.assertIn("resolved conflicts", check((self.fake / "body.md").read_text(), merged, [tip], str(self.wt))[1])

        self.answer([{**P3, "severity": "P1", "correctness": True, "title": "resolution drops the upstream value"}])
        blocked = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(blocked.returncode, 0, blocked.stderr)
        self.assertIn(f"Clean head: {clean} from {self.base}", (self.fake / "body.md").read_text())
        automatic = subprocess.run(["git", "-C", str(self.wt), "merge-tree", "--write-tree", own, tip], env=self.env, capture_output=True, text=True).stdout.split()[0]
        prompt = self.prompt(merged)
        self.assertIn(f"git diff {clean} {own}  # commits on the branch\ngit diff {automatic} {merged}  # conflict resolution", prompt)
        self.assertNotIn(f"{clean}..HEAD", prompt)
        self.assertNotIn("upstream.go", self.git("diff", "--name-only", automatic, merged))

        (self.wt / "a.go").write_text("both, fixed\n")
        fixed = self.commit("fix resolution")
        self.answer([])
        r = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"git diff {merged} {fixed}  # commits on the branch", self.prompt(fixed))
        body = (self.fake / "body.md").read_text()
        self.assertIn(f"Clean head: {fixed} from {tip}", body)
        self.assertEqual(check(body, fixed, [tip], str(self.wt)), (True, f"review covers {fixed[:12]}"))

        # A second base merge continues from the advanced head, and the line limit still counts from the first clean head.
        tip2 = self.advance_base({"a.go": "upstream 2\n"})
        self.merge_base_branch(tip2, {"a.go": "both 2\n"})
        (self.wt / "c.go").write_text("x\n" * 190)
        self.commit("grow")
        over = self.review("--since", fixed, "--pr", "1", base=tip2)
        self.assertEqual(over.returncode, 2)
        self.assertRegex(over.stderr, r"cumulative follow-up delta .* \(limit 200\)")
        self.assertIn(f"Clean head: {fixed} from {tip}", (self.fake / "body.md").read_text())

    def test_followup_after_a_plain_base_merge_reviews_only_the_branch_commits(self) -> None:
        clean = self.git("rev-parse", "HEAD")
        self.record_clean(clean, self.base)
        tip = self.advance_base({"upstream.go": "u\n" * 300})
        merged = self.merge_base_branch(tip)
        (self.wt / "b.go").write_text("own fix\n")
        fixed = self.commit("own fix")
        self.answer([])
        r = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(r.returncode, 0, r.stderr)
        prompt = self.prompt(fixed)
        self.assertIn(f"git diff {merged} {fixed}  # commits on the branch", prompt)
        self.assertNotIn(f"{clean}..HEAD", prompt)
        self.assertIn(f"Clean head: {fixed} from {tip}", (self.fake / "body.md").read_text())

    def test_followup_with_a_merge_refuses_stacked_prs_and_other_bases_before_starting_a_reviewer(self) -> None:
        clean = self.git("rev-parse", "HEAD")
        self.record_clean(clean, self.base)
        tip = self.advance_base({"upstream.go": "u\n"})
        self.merge_base_branch(tip)
        (self.wt / "b.go").write_text("own fix\n")
        self.commit("own fix")
        self.answer([])
        (self.fake / "prbaseref").write_text("parent")
        stacked = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(stacked.returncode, 2)
        self.assertIn("does not target the default branch", stacked.stderr)
        (self.fake / "prbaseref").unlink()
        (self.fake / "prbase").write_text(self.base)
        retargeted = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(retargeted.returncode, 2)
        self.assertIn("is not PR 1's base", retargeted.stderr)
        self.assertEqual(self.calls(), [])

    def test_since_without_a_pr_still_reviews_a_plain_base_merge(self) -> None:
        clean = self.git("rev-parse", "HEAD")
        tip = self.advance_base({"upstream.go": "u\n"})
        merged = self.merge_base_branch(tip)
        self.answer([])
        r = self.review("--since", clean, base=tip)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"Read git diff {clean}..HEAD", self.prompt(merged))

    def test_followup_reads_merge_attributes_from_the_merged_branch(self) -> None:
        (self.wt / ".gitattributes").write_text("a.go -merge\n")
        (self.wt / "a.go").write_text("1\n2\n3\n4\n5\n")
        fork = self.commit("lines")
        (self.fake / "prbase").write_text(fork)
        (self.wt / "a.go").write_text("own\n2\n3\n4\n5\n")
        clean = self.commit("own line")
        self.record_clean(clean, fork)
        tip = self.advance_base({"a.go": "1\n2\n3\n4\nupstream\n"})
        merged = self.merge_base_branch(tip, {"a.go": "own\n2\n3\n4\nupstream\n"})
        (self.wt / ".gitattributes").write_text("")
        fixed = self.commit("drop the attribute")
        self.answer([])
        r = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"# conflict resolution in merge {merged[:12]}", self.prompt(fixed))

        # Local merge.default=union and merge.conflictStyle=diff3 must not hide conflicts or inflate line counts vs CI.
        (self.wt / "a.go").write_text("1\n2\n3\n4\n5\n")
        fork2 = self.commit("reset lines")
        (self.fake / "prbase").write_text(fork2)
        (self.wt / "a.go").write_text("1\n2\nbranch\n4\n5\n")
        clean2 = self.commit("branch edit")
        self.record_clean(clean2, fork2)
        tip2 = self.advance_base({"a.go": "1\n2\nupstream\n4\n5\n"})
        merged2 = self.merge_base_branch(tip2, {"a.go": "1\n2\nbranch\nupstream\n4\n5\n"})
        self.git("config", "merge.default", "union")
        self.git("config", "merge.conflictStyle", "diff3")
        try:
            self.answer([])
            r2 = self.review("--since", clean2, "--pr", "1", base=tip2)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn(f"# conflict resolution in merge {merged2[:12]}", self.prompt(merged2))
            self.assertIn(f"Clean head: {merged2} from {tip2}", (self.fake / "body.md").read_text())
        finally:
            self.git("config", "--unset", "merge.default")
            self.git("config", "--unset", "merge.conflictStyle")

        # Local info/attributes with merge or binary rules must be refused even from a subdirectory,
        # while a harmless filename containing "merge" is allowed.
        info_attrs = Path(self.wt) / ".git" / "info" / "attributes"
        info_attrs.parent.mkdir(parents=True, exist_ok=True)
        sub = Path(self.wt) / "sub"
        sub.mkdir(exist_ok=True)
        info_attrs.write_text("* merge=union\n")
        try:
            local_attr_refusal = self.review("--since", clean2, "--pr", "1", base=tip2, cwd=sub)
            self.assertEqual(local_attr_refusal.returncode, 2)
            self.assertIn("info/attributes", local_attr_refusal.stderr)
            info_attrs.write_text("*.go binary\n")
            bin_attr_refusal = self.review("--since", clean2, "--pr", "1", base=tip2, cwd=sub)
            self.assertEqual(bin_attr_refusal.returncode, 2)
            self.assertIn("info/attributes", bin_attr_refusal.stderr)
            info_attrs.write_text('"docs merge notes.txt" text\n')
            self.answer([])
            harmless_ok = self.review("--since", clean2, "--pr", "1", base=tip2, cwd=sub)
            self.assertEqual(harmless_ok.returncode, 0, harmless_ok.stderr)
        finally:
            info_attrs.unlink(missing_ok=True)

        # Local merge.renames=false / diff.renames=false must not hide rename/rename conflicts vs CI.
        (self.wt / "r.go").write_text("same content\n" * 5)
        fork3 = self.commit("add r.go")
        (self.fake / "prbase").write_text(fork3)
        self.git("mv", "r.go", "branch_r.go")
        clean3 = self.commit("branch rename")
        self.record_clean(clean3, fork3)
        self.git("switch", "-q", "-c", "upstream-rename", fork3)
        self.git("mv", "r.go", "base_r.go")
        self.git("commit", "-q", "-m", "base rename")
        tip3 = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "main")
        (self.fake / "prbase").write_text(tip3)
        merged3 = self.merge_base_branch(tip3, {"branch_r.go": "same content\n" * 5})
        self.git("config", "merge.renames", "false")
        self.git("config", "diff.renames", "false")
        try:
            self.answer([])
            r3 = self.review("--since", clean3, "--pr", "1", base=tip3)
            self.assertEqual(r3.returncode, 0, r3.stderr)
            self.assertIn(f"# conflict resolution in merge {merged3[:12]}", self.prompt(merged3))
        finally:
            self.git("config", "--unset", "merge.renames")
            self.git("config", "--unset", "diff.renames")

    def test_followup_reviews_a_conflict_resolved_by_keeping_the_file_git_left(self) -> None:
        original = self.git("rev-parse", "HEAD")
        (self.fake / "prbase").write_text(original)
        self.git("rm", "-q", "a.go")
        clean = self.commit("delete a.go")
        self.record_clean(clean, original)
        tip = self.advance_base({"a.go": "upstream\n" * 300})
        merged = self.merge_base_branch(tip, {"a.go": "upstream\n" * 300})
        automatic = subprocess.run(["git", "-C", str(self.wt), "merge-tree", "--write-tree", clean, tip], env=self.env, capture_output=True, text=True)
        self.assertEqual((automatic.returncode, automatic.stdout.split()[0]), (1, self.git("rev-parse", "HEAD^{tree}")))
        self.assertIn("resolved conflicts", check((self.fake / "body.md").read_text(), merged, [tip], str(self.wt))[1])

        self.answer([])
        r = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.calls()), 1)
        self.assertRegex(self.prompt(merged), rf"{merged}  # conflict resolution in merge .*; conflicted files: a\.go\n")
        body = (self.fake / "body.md").read_text()
        self.assertIn(f"Clean head: {merged} from {tip}", body)
        self.assertTrue(check(body, merged, [tip], str(self.wt))[0])

    def test_followup_refuses_unreviewed_merges_before_starting_a_reviewer(self) -> None:
        clean = self.git("rev-parse", "HEAD")
        self.record_clean(clean, self.base)
        self.answer([])
        tip = self.advance_base({"upstream.go": "u\n"})
        self.merge_base_branch(tip)
        plain = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(plain.returncode, 2)
        self.assertIn("only plain merges of the base", plain.stderr)
        self.assertTrue(check((self.fake / "body.md").read_text(), self.git("rev-parse", "HEAD"), [tip], str(self.wt))[0])

        # A custom merge driver resolves conflicts here that CI, which has none, still reports.
        self.git("config", "merge.keep.driver", "true")
        driver = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(driver.returncode, 2)
        self.assertIn("custom merge drivers", driver.stderr)
        self.git("config", "--unset", "merge.keep.driver")

        # A merge of anything the base does not have, such as an unreviewed parent branch, is not a base merge.
        self.git("switch", "-q", "-c", "parent", self.base)
        (self.wt / "parent.go").write_text("unreviewed\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "parent")
        parent = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "main")
        self.merge_base_branch(parent)
        foreign = self.review("--since", clean, "--pr", "1", base=tip)
        self.assertEqual(foreign.returncode, 2)
        self.assertIn("not on the PR's base", foreign.stderr)
        self.assertEqual(self.calls(), [])

    def test_post_clean_followup_refuses_wrong_fork_and_owner_accepted(self) -> None:
        clean_head = self.git("rev-parse", "HEAD")
        new_base = self.advance_base({"upstream.go": "u\n"})
        self.git("merge", "-q", "--no-edit", new_base)
        (self.wt / "a.go").write_text("post-merge fix\n")
        merged_head = self.commit("fix after merge")
        # The record must name the fork its Clean head was reviewed against.
        self.record_clean(clean_head, new_base)
        self.answer([])
        r_moved = self.review("--since", clean_head, "--pr", "1", base=new_base)
        self.assertEqual(r_moved.returncode, 2)
        self.assertIn("PR merge base changed", r_moved.stderr)
        # owner-accepted without a Clean head: <sha> from <fork> in the review section is refused.
        owner_body = (
            f"Intro\n\nClean head: owner-accepted {merged_head}\n\n"
            "<!-- converge-pr:review:start -->\n### Review\n\n"
            f"Round 1 at {merged_head[:12]}: Codex 1, 1 to fix.\n"
            f"Rounds used: 1 of 1. Handed back: open\nClean head: none yet from {new_base}\n<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(owner_body)
        (self.wt / "a.go").write_text("post-accept lint fix\n")
        self.commit("post accept")
        r_own = self.review("--since", merged_head, "--pr", "1", base=new_base)
        self.assertEqual(r_own.returncode, 2)
        self.assertIn("existing Clean head", r_own.stderr)

    def test_post_clean_followup_hardening_mode_switch_revoke_conflict_tokens_and_markers(self) -> None:
        # 1) Whole-PR review cannot bypass an unresolved follow-up P1 on the same head, and preserves Follow-ups used.
        self.answer([])
        self.assertEqual(self.review("--pr", "1").returncode, 0)
        clean1 = self.git("rev-parse", "HEAD")
        (self.wt / "a.go").write_text("fix1\n")
        bad_head = self.commit("fix1")
        # Include literal $& and $` in finding/evidence to verify no JS String.replace token expansion.
        self.answer([{**P2, "severity": "P1", "title": "bad $& and $` expansion"}])
        self.assertEqual(self.review("--since", clean1, "--pr", "1").returncode, 0)
        body_bad = (self.fake / "body.md").read_text()
        self.assertIn("bad $& and $` expansion", body_bad)
        self.assertFalse(check(body_bad, bad_head, [self.base], str(self.wt))[0])
        self.answer([])
        bypass = self.review("--pr", "1", "--last")
        self.assertEqual(bypass.returncode, 2)
        self.assertIn("unresolved follow-up review", bypass.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), body_bad)
        # 2) Fix and advance cleanly, then burn blocker 2; trailing whitespace on Follow-ups used must not reset the cap.
        (self.wt / "a.go").write_text("fix2\n")
        clean2 = self.commit("fix2")
        self.answer([])
        self.assertEqual(self.review("--since", clean1, "--pr", "1").returncode, 0)
        body_clean2 = (self.fake / "body.md").read_text()
        self.assertIn(f"Clean head: {clean2} from {self.base}", body_clean2)
        self.assertIn("Follow-ups used: 1 of 2.", body_clean2)
        (self.fake / "body.md").write_text(body_clean2.replace("Follow-ups used: 1 of 2.", "Follow-ups used: 2 of 2.   "))
        (self.wt / "a.go").write_text("fix3\n")
        self.commit("fix3")
        self.answer([{**P2, "severity": "P1", "title": "still broken"}])
        self.assertEqual(self.review("--since", clean2, "--pr", "1").returncode, 2)
        # The capped blocker also prevents switching to --last until the fix is pushed.
        self.answer([])
        blocked = self.review("--pr", "1", "--last")
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("unresolved follow-up review", blocked.stderr)
        self.push_empty_commit()
        unchanged = self.review("--pr", "1", "--last")
        self.assertEqual(unchanged.returncode, 2)
        self.assertIn("commit tree is unchanged", unchanged.stderr)
        (self.wt / "a.go").write_text("repaired fix3\n")
        head3 = self.commit("repaired fix3")
        self.assertEqual(self.review("--pr", "1", "--last").returncode, 0)
        body_after_whole = (self.fake / "body.md").read_text()
        self.assertIn("Follow-ups used: 2 of 2.", body_after_whole)
        self.assertIn(f"Clean head: {head3} from {self.base}", body_after_whole)
        (self.wt / "a.go").write_text("fix4\n")
        self.commit("fix4")
        self.answer([{**P2, "severity": "P1", "title": "another blocker"}])
        self.assertEqual(self.review("--since", head3, "--pr", "1").returncode, 2)
        # 3) Late P1 blocker revokes a clean follow-up on the same head, while an advisory P2 does not.
        self.git("reset", "--hard", clean2)
        self.git("push", "-q", "--force", "origin", "main")
        (self.fake / "prhead").write_text(clean2)
        (self.fake / "body.md").write_text(body_clean2)
        self.answer([{**P2, "severity": "P1", "title": "late blocker"}])
        rev = self.review("--opus-first", "--since", clean1, "--pr", "1")
        self.assertEqual(rev.returncode, 0, rev.stderr)
        body_rev = (self.fake / "body.md").read_text()
        self.assertIn(f"Clean head: none yet from {self.base}", body_rev)
        self.assertFalse(check(body_rev, clean2, [self.base], str(self.wt))[0])
        # 4) Multiple Clean head lines inside the review section are rejected as ambiguous.
        (self.fake / "body.md").write_text(
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            f"Rounds used: 1 of 1. Ready.\nClean head: {clean1} from {self.base}\nClean head: {clean2} from {self.base}\n<!-- converge-pr:review:end -->\n"
        )
        r_ambig = self.review("--since", clean2, "--pr", "1")
        self.assertEqual(r_ambig.returncode, 2)
        self.assertIn("ambiguous Clean head", r_ambig.stderr)

    def test_post_clean_followup_caps_cumulative_lines_across_clean_edits(self) -> None:
        clean_head = self.git("rev-parse", "HEAD")
        wf_body = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            f"Rounds used: 1 of 1. Ready.\nClean head: {clean_head} from {self.base}\n<!-- converge-pr:review:end -->\n"
        )
        (self.fake / "body.md").write_text(wf_body)
        (self.wt / "part1.go").write_text("x\n" * 120)
        head1 = self.commit("part1")
        self.answer([])
        self.assertEqual(self.review("--since", clean_head, "--pr", "1").returncode, 0)
        (self.wt / "part2.go").write_text("y\n" * 120)
        self.commit("part2")
        r_cum = self.review("--since", head1, "--pr", "1")
        self.assertEqual(r_cum.returncode, 2)
        self.assertIn("cumulative follow-up delta", r_cum.stderr)

    def test_pr_rest_accepts_full_url_and_rejects_invalid_identifier(self) -> None:
        for flag, val, msg in (("--pr", "not-a-pr", "invalid PR identifier"), ("--pr", "", "invalid PR identifier"), ("--wait", "abc", "invalid --wait"), ("--wait", "", "invalid --wait")):
            r_inv = self.review(flag, val)
            self.assertEqual(r_inv.returncode, 2)
            self.assertIn(msg, r_inv.stderr)
        self.assertEqual(self.calls(), [])
        r_url = self.review("--pr", "https://github.com/acme/repo/pull/42")
        self.assertEqual(r_url.returncode, 0, r_url.stderr)
        r_ghe = self.review("--pr", "https://ghe.example.com/acme/repo/pull/7")
        self.assertEqual(r_ghe.returncode, 0, r_ghe.stderr)
        url_calls = (self.fake / "gh-calls").read_text().splitlines()
        self.assertTrue(any("api --hostname github.com repos/acme/repo/pulls/42" in c for c in url_calls), url_calls)
        self.assertTrue(any("api --hostname github.com -X PATCH repos/acme/repo/pulls/42" in c for c in url_calls), url_calls)
        self.assertTrue(any("api --hostname ghe.example.com repos/acme/repo/pulls/7" in c for c in url_calls), url_calls)
        self.assertFalse(any("pr view" in c or "pr edit" in c for c in url_calls), url_calls)
        # Numeric --pr with an SSH alias omits --hostname; GHE HTTPS origin passes --hostname unless GH_HOST is set;
        # ssh.github.com maps to github.com.
        orig_url = self.git("remote", "get-url", "origin")
        try:
            self.git("remote", "set-url", "origin", "git@github-work:acme/repo.git")
            (self.fake / "gh-calls").unlink(missing_ok=True)
            r_num = self.review("--pr", "1")
            self.assertEqual(r_num.returncode, 0, r_num.stderr)
            num_calls = (self.fake / "gh-calls").read_text().splitlines()
            self.assertTrue(any("api repos/{owner}/{repo}/pulls/1" in c for c in num_calls), num_calls)
            self.assertFalse(any("--hostname github-work" in c for c in num_calls), num_calls)

            self.git("remote", "set-url", "origin", "https://ghe.example.com/acme/repo.git")
            (self.fake / "gh-calls").unlink(missing_ok=True)
            r_ghe_num = self.review("--pr", "1")
            self.assertEqual(r_ghe_num.returncode, 0, r_ghe_num.stderr)
            ghe_num_calls = (self.fake / "gh-calls").read_text().splitlines()
            self.assertTrue(any("api --hostname ghe.example.com repos/{owner}/{repo}/pulls/1" in c for c in ghe_num_calls), ghe_num_calls)

            self.git("remote", "set-url", "origin", "ssh://git@ssh.github.com:443/acme/repo.git")
            (self.fake / "gh-calls").unlink(missing_ok=True)
            r_ssh443 = self.review("--pr", "1")
            self.assertEqual(r_ssh443.returncode, 0, r_ssh443.stderr)
            ssh443_calls = (self.fake / "gh-calls").read_text().splitlines()
            self.assertTrue(any("api --hostname github.com repos/{owner}/{repo}/pulls/1" in c for c in ssh443_calls), ssh443_calls)
        finally:
            self.git("remote", "set-url", "origin", orig_url)

    def test_non_goals_forwarded_to_detached_worker_and_redesign_blocks_small_clean_head(self) -> None:
        # 1) --non-goals must reach the detached worker prompt and share one request directory.
        self.answer([])
        r = self.review("--non-goals", "NONGOAL-MARKER-42")
        self.assertEqual(r.returncode, 0, r.stderr)
        prompt_text = (self.fake / "prompt.txt").read_text() if (self.fake / "prompt.txt").exists() else ""
        common = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        dirs = list((common / "codex-review").iterdir())
        self.assertEqual(len(dirs), 1, f"parent and worker diverged into multiple dirs: {dirs}")
        # Verify worker prompt file inside the single review dir includes the non-goal.
        prompt_files = list(dirs[0].glob("*prompt*")) + ([self.fake / "prompt.txt"] if (self.fake / "prompt.txt").exists() else [])
        combined = prompt_text + "\n".join(p.read_text() for p in prompt_files if p.exists())
        self.assertIn("NONGOAL-MARKER-42", combined)

        # 2) design_verdict=redesign with 0 findings must NOT write Clean head on --pr.
        ans = json.loads((self.fake / "answer.json").read_text())
        ans["design_verdict"] = "redesign"
        ans["design_reason"] = "heavy state machine"
        (self.fake / "answer.json").write_text(json.dumps(ans))
        r2 = self.review("--pr", "1", "--done", "redesign check")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        v2 = json.loads(r2.stdout)
        self.assertEqual(v2["design_verdict"], "redesign")
        body = (self.fake / "body.md").read_text()
        self.assertIn("Not small", body)
        self.assertIn("design_verdict=redesign", body)
        self.assertIn("Clean head: none yet", body)


if __name__ == "__main__":
    unittest.main()
