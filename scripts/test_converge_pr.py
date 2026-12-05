"""Runs the converge-pr workflow with stub agents and a fake gh; real git, jq and bash."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "plugins" / "engineering-workflows" / "workflows" / "converge-pr.js"

# Shell steps for the bot phase and the line count run for real; every other agent returns a scripted answer.
HARNESS = r"""
const fs = require('fs'), path = require('path'), { spawnSync } = require('child_process')
const [wf, scenFile] = process.argv.slice(2)
const S = JSON.parse(fs.readFileSync(scenFile, 'utf8'))
const src = fs.readFileSync(wf, 'utf8').replace(/^export const meta/m, 'const meta')
const run = new (async () => {}).constructor('args', 'agent', 'parallel', 'phase', 'log', src)
let head = S.head || 'a'.repeat(40), commits = 0
const calls = [], prompts = {}
const shell = (cmd) => {
  const r = spawnSync('/bin/bash', ['-c', cmd], { encoding: 'utf8', env: { ...process.env, PATH: S.path } })
  return { exitCode: r.status, output: ((r.stdout || '') + (r.stderr || '')).slice(-6000) }
}
async function agent(prompt, { label }) {
  calls.push(label)
  prompts[label] = prompt
  if ((S.moves || []).includes(label)) head = 'f'.repeat(40) // HEAD advances under this step
  if ((S.nulls || []).includes(label)) return null // an agent that died
  const fx = (S.fixers || {})[label]
  if (/^(fetch base|changes since clean head|bot wait|read bot threads|reply to bot threads|write PR body|count (lines|after rewrite)$)/.test(label)) {
    const m = label.match(/^bot wait (\d+)/)
    const commit = (oid, nodes) => ({ commit: { oid, statusCheckRollup: { contexts: { nodes } } } })
    if (m) fs.writeFileSync(path.join(S.fake, 'threads.json'), JSON.stringify({ data: { node: { headRefOid: head,
      commits: { nodes: [commit('b'.repeat(40), S.older), commit(head, S.contexts)] }, reviewThreads: { nodes: S.threads[m[1] - 1] || [] } } } }))
    const r = shell(prompt.split('\n').slice(2, -1).join('\n'))
    // A model relaying the output may swap two opaque ids.
    if (S.garble && /^read bot threads/.test(label)) r.output = r.output.replace(/PRRT_[12]\b/g, (x) => x === 'PRRT_1' ? 'PRRT_2' : 'PRRT_1')
    return r
  }
  if (label === 'head' || /pushed$/.test(label)) return { exitCode: 0, output: head }
  if (/^gate/.test(label)) return { exitCode: 0, output: S.gateOutput || 'LOG=/dev/null\nEXIT=0' }
  if (/^codex review/.test(label)) return { exitCode: 0, output: 'EXIT=0\nFILE=/dev/null' }
  if (/^convert codex/.test(label)) return { complete: true, findings: [] }
  if (/exclusions$/.test(label)) return { paths: shell(prompt.match(/`([^`]+)`/)[1]).output.split('\n').filter((l) => /_test/.test(l)) }
  if (label === 'size check') return S.size
  if (label === 'risk check') return S.risk || { risky: true, reason: 'changes state' }
  if (/^deep review r(\d)/.test(label)) return { findings: (S.deep || {})[label.slice(-1)] || [] }
  if (/^bot threads/.test(label)) {
    const t = JSON.parse(fs.readFileSync(prompt.match(/(\S+converge-bot-threads\.json)/)[1], 'utf8'))
    if (S.garble) [t[0].thread, t[1].thread] = [t[1].thread, t[0].thread]
    return { threads: t }
  }
  if (fx) {
    if (fx.commit) head = String(++commits).repeat(40)
    return { outcome: 'done', reason: '', dispositions: fx.dispositions }
  }
  if (/^closure/.test(label)) return { results: [...new Set([...prompt.matchAll(/"id":"([^"]+)"/g)].map((m) => m[1]))].map((id) => ({ id, closed: !(S.keep || []).includes(id), reason: 'ok' })) }
  if (/^arbiter/.test(label)) return { verdict: 'rejection-valid', reason: 'ok' }
  throw new Error(`unexpected agent ${label}`)
}
const parallel = (fns) => Promise.all(fns.map((f) => f()))
run(S.args, agent, parallel, () => {}, () => {})
  .then((result) => ({ result }), (e) => ({ error: String(e.message || e) }))
  .then((out) => console.log(JSON.stringify({ ...out, calls, prompts })))
"""

# Query n serves $FAKE/q<n>.json when present (an empty one fails), else the pass's threads.json; later pages only when paginated.
# Body read n fails when $FAKE/view.fail holds n; an edit fails when $FAKE/edit.fail exists.
# The default branch is $FAKE/default when present, else the checked-out branch.
GH = """#!/bin/sh
case "$1 $2" in
  "pr view") case "$*" in
    *body*) n=$(( $(cat "$FAKE/views" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/views"
            [ "$n" != "$(cat "$FAKE/view.fail" 2>/dev/null)" ] || exit 1; cat "$FAKE/body.md" 2>/dev/null || : ;;
    *) echo PR_ID ;; esac ;;
  "pr edit") [ ! -f "$FAKE/edit.fail" ] || exit 1; cp "$5" "$FAKE/body.md" ;;
  "repo view") cat "$FAKE/default" 2>/dev/null || git symbolic-ref --short HEAD ;;
  "api graphql") case "$*" in
    *mutation*) echo "$*" >> "$FAKE/mutations.log"; echo '{}' ;;
    *) n=$(( $(cat "$FAKE/n" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/n"
       q="$FAKE/q$n.json"; [ -f "$q" ] || q="$FAKE/threads.json"; [ -s "$q" ] || exit 1
       case "$*" in *--paginate*'$endCursor'*pageInfo*) cat "$q" ;; *) jq -c -n input "$q" ;; esac ;;
  esac ;;
esac
"""
CODERABBIT = {"__typename": "StatusContext", "context": "CodeRabbit", "state": "SUCCESS",
              "description": "Review completed", "creator": {"login": "coderabbitai"}}


def thread(i: int, body: str, author: dict | None = None) -> dict:
    author = author or {"__typename": "Bot", "login": "coderabbitai"}
    return {"id": f"PRRT_{i}", "isResolved": False, "path": "a.go", "line": 10 + i,
            "comments": {"nodes": [{"author": author, "body": body}]}}


def disp(id_: str, action: str, **extra) -> dict:
    return {"id": id_, "action": action, "reason": f"{action} {id_}", **extra}


@unittest.skipUnless(shutil.which("node") and shutil.which("jq") and shutil.which("git"), "needs node, jq and git")
class ConvergeBotsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "gh").write_text(GH)
        (self.bin / "gh").chmod(0o755)
        (self.bin / "sleep").write_text("#!/bin/sh\n")
        (self.bin / "sleep").chmod(0o755)
        self.wt = self.tmp / "wt"
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", str(self.wt)], check=True, env=env)
        for cmd in (["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
                    ["remote", "add", "origin", str(self.wt)]):
            subprocess.run(["git", "-C", str(self.wt), *cmd], check=True, env=env)

    def polls(self) -> int:
        return int((self.fake / "n").read_text())

    def snapshot(self, threads: list, contexts: list, older: list | None = None) -> str:
        commit = lambda oid, nodes: {"commit": {"oid": oid, "statusCheckRollup": {"contexts": {"nodes": nodes}}}}
        return json.dumps({"data": {"node": {"headRefOid": "a" * 40, "commits": {"nodes": [
            commit("b" * 40, older or []), commit("a" * 40, contexts)]}, "reviewThreads": {"nodes": threads}}}})

    def mutations(self) -> list[str]:
        log = self.fake / "mutations.log"
        return log.read_text().splitlines() if log.exists() else []

    def run_workflow(self, threads: list, fixers: dict | None = None, deep: dict | None = None,
                     path: str | None = None, garble: bool = False, gate_output: str | None = None,
                     contexts: list | None = None, older: list | None = None, size: dict | None = None,
                     nulls: list | None = None, moves: list | None = None, body: str = "", risk: dict | None = None,
                     head: str | None = None, keep: list | None = None, **args) -> dict:
        (self.fake / "body.md").write_text(body)
        (self.fake / "views").unlink(missing_ok=True)
        scen = {
            "args": {"wt": str(self.wt), "base": "HEAD", "pr": "1", "gate": "true", "done": "x",
                     "budget": {"lines": 100}, "skipSizeCheck": True, **args},
            "threads": threads, "fixers": fixers or {}, "deep": deep or {}, "fake": str(self.fake), "garble": garble,
            "gateOutput": gate_output, "contexts": [CODERABBIT] if contexts is None else contexts,
            "older": older or [], "size": size, "nulls": nulls or [], "moves": moves or [], "risk": risk, "head": head, "keep": keep or [],
            "path": path or f"{self.bin}{os.pathsep}{os.environ['PATH']}",
        }
        (self.tmp / "scen.json").write_text(json.dumps(scen))
        (self.tmp / "harness.cjs").write_text(HARNESS)
        out = subprocess.run(["node", str(self.tmp / "harness.cjs"), str(WORKFLOW), str(self.tmp / "scen.json")],
                             check=True, capture_output=True, text=True,
                             env={**os.environ, "FAKE": str(self.fake), "GIT_CONFIG_GLOBAL": "/dev/null"})
        return json.loads(out.stdout)

    def test_bot_revert_reopens_the_review_fix_it_undoes(self) -> None:
        out = self.run_workflow(
            [[thread(1, "**Undo this**")]],
            deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                    "bot fixer": {"commit": True, "dispositions": [disp("B1", "reverted", causedBy="D1.1")]}},
        )
        r = out["result"]
        self.assertFalse(r["ready"])
        self.assertIn("D1.1", [f["id"] for f in r["open"]])
        self.assertFalse(any(f.startswith("D1.1") for f in r["fixed"]))

    def test_gate_reads_exit_code_when_step_reorders_lines(self) -> None:
        out = self.run_workflow([[]], gate_output="EXIT=0\nLOG=/dev/null\nTail of output:\nall tests pass")
        self.assertNotIn("error", out)
        self.assertTrue(out["result"]["ready"])

    def test_gate_passes_when_the_step_repeats_the_log_path_differently(self) -> None:
        for gate_output in ("LOG=/dev/null\nEXIT=0\nLOG=/dev/null ", "LOG=/dev/null\nEXIT=0\nLOG=/tmp/x.log"):
            out = self.run_workflow([[]], gate_output=gate_output)
            self.assertNotIn("error", out)
            self.assertTrue(out["result"]["ready"])

    def test_gate_fails_closed_on_conflicting_exit_codes(self) -> None:
        out = self.run_workflow([[]], gate_output="LOG=/dev/null\nEXIT=1\nEXIT=0")
        self.assertFalse(out["result"]["ready"])
        self.assertIn("no single exit code", out["result"]["handBack"])

    def test_p1_bot_thread_is_not_parked_as_follow_up(self) -> None:
        out = self.run_workflow([[thread(1, "_Major_ **Race**")]], replyBots=True,
                                fixers={"bot fixer": {"dispositions": [disp("B1", "follow-up")]}})
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(self.mutations(), [])

    def test_replies_only_when_allowed(self) -> None:
        fixers = {"bot fixer": {"dispositions": [disp("B1", "rejected")]}}
        out = self.run_workflow([[thread(1, "**Wrong**")]], fixers=fixers)
        self.assertTrue(out["result"]["ready"])
        self.assertEqual(self.mutations(), [])
        self.assertTrue(any("not posted" in b for b in out["result"]["bots"]))
        out = self.run_workflow([[thread(1, "**Wrong**")]], fixers=fixers, replyBots=True)
        self.assertTrue(out["result"]["ready"])
        self.assertEqual(len(self.mutations()), 1)

    def test_second_pass_hand_back_reports_the_new_threads(self) -> None:
        out = self.run_workflow([[thread(1, "**A**")], [thread(2, "**B**")]], replyBots=True,
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        r = out["result"]
        self.assertFalse(r["ready"])
        self.assertEqual([f["title"] for f in r["open"]], ["B"])

    def test_nit_threads_are_listed_without_a_fixer(self) -> None:
        out = self.run_workflow([[thread(1, "_🧹 Nitpick_ | _🔵 Trivial_\n\n**Rename x**")]], replyBots=True)
        self.assertNotIn("bot fixer", out["calls"])
        self.assertTrue(out["result"]["ready"])
        self.assertTrue(any("Rename x" in f for f in out["result"]["followUps"]))

    def test_rate_limited_bot_is_reported(self) -> None:
        out = self.run_workflow([[]], contexts=[{**CODERABBIT, "description": "Review rate limited"}])
        self.assertTrue(out["result"]["ready"])
        self.assertTrue(any("rate limited" in b for b in out["result"]["bots"]))
        out = self.run_workflow([[]], contexts=[{**CODERABBIT, "description": "Review skipped: reviews are disabled"}])
        self.assertTrue(any("Review skipped" in b for b in out["result"]["bots"]))

    def test_many_long_threads_survive_the_shell_step(self) -> None:
        threads = [thread(i, f"**Finding {i}**\n\n" + "x" * 2000) for i in range(1, 26)]
        out = self.run_workflow([threads], replyBots=True,
                                fixers={"bot fixer": {"dispositions": [disp(f"B{i}", "rejected") for i in range(1, 26)]}})
        self.assertNotIn("error", out)
        self.assertEqual(len(self.mutations()), 25)

    def test_replies_use_thread_ids_from_the_file(self) -> None:
        fixers = {"bot fixer": {"dispositions": [disp("B1", "rejected"), disp("B2", "rejected")]}}
        self.run_workflow([[thread(1, "**A**"), thread(2, "**B**")]], fixers=fixers, replyBots=True, garble=True)
        for n in (1, 2):
            self.assertTrue(any(f"t=PRRT_{n} " in m and f"rejected B{n}" in m for m in self.mutations()), self.mutations())

    def test_replies_need_a_boolean_opt_in(self) -> None:
        fixers = {"bot fixer": {"dispositions": [disp("B1", "rejected")]}}
        self.run_workflow([[thread(1, "**Wrong**")]], fixers=fixers, replyBots="false")
        self.assertEqual(self.mutations(), [])

    def test_low_severity_bugbot_thread_is_triaged(self) -> None:
        out = self.run_workflow([[thread(1, "### Wrong model name\n\n**Low Severity**")]],
                                fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertIn("bot fixer", out["calls"])

    def test_one_revert_settles_two_bot_threads(self) -> None:
        out = self.run_workflow(
            [[thread(1, "**Undo this**"), thread(2, "**Also undo**")]],
            deep={"1": [{"severity": "P2", "file": "a.go", "title": "tidy", "scenario": "s"}]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                    "bot fixer": {"commit": True, "dispositions": [disp("B1", "reverted", causedBy="D1.1"),
                                                                    disp("B2", "reverted", causedBy="D1.1")]}},
        )
        r = out["result"]
        self.assertTrue(r["ready"], r)
        self.assertEqual(sum(f.startswith("D1.1") for f in r["followUps"]), 1)

    def test_second_pass_nit_is_listed_not_handed_back(self) -> None:
        out = self.run_workflow([[thread(1, "**A**")], [thread(2, "_🧹 Nitpick_\n\n**Rename y**")]],
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertTrue(any("Rename y" in f for f in out["result"]["followUps"]))
        # The record names the head the bot fix moved to, which the closure check verified.
        self.assertIn("Clean head: " + "1" * 40 + "\n", (self.fake / "body.md").read_text())

    def test_bot_commit_without_a_checked_fix_is_not_recorded_clean(self) -> None:
        out = self.run_workflow([[thread(1, "**A**")]], replyBots=True,
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "rejected")]}})
        self.assertFalse(out["result"]["ready"], out["result"])
        self.assertIn("Clean head: none yet\n", (self.fake / "body.md").read_text())
        # A rejection on the unchecked head stays open: no reply, no resolve.
        self.assertEqual(self.mutations(), [])
        self.assertEqual([f["id"] for f in out["result"]["open"]], ["B1"])

    def test_missing_jq_fails_before_any_review_round(self) -> None:
        nojq = self.tmp / "nojq"
        nojq.mkdir()
        for tool in ("git", "cat", "cp", "tr", "grep", "awk", "sed", "tail"):
            os.symlink(shutil.which(tool), nojq / tool)
        os.symlink(self.bin / "gh", nojq / "gh")
        saved = "<!-- converge-pr:review:start -->\nRounds used: 3 of 3. Ready.\n<!-- converge-pr:review:end -->\n"
        out = self.run_workflow([[]], path=str(nojq), body=saved)
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(out["result"]["roundsUsed"], 0)
        self.assertFalse(any(c.startswith(("codex review", "deep review")) for c in out["calls"]))
        self.assertEqual((self.fake / "body.md").read_text(), saved)

    def test_failure_returns_the_rounds_used(self) -> None:
        out = self.run_workflow([[]], gate_output="LOG=/dev/null\nEXIT=1\nsecret-dsn",
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "exploit-steps"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertNotIn("error", out)
        self.assertEqual(r["roundsUsed"], 1)
        self.assertIn("gate r1 failed", r["handBack"])
        self.assertEqual([f["id"] for f in r["open"]], ["D1.1"])
        posted = (self.fake / "body.md").read_text()
        self.assertIn("Handed back: failed: gate r1 failed (exit 1)\nClean head: none yet\n", posted)
        self.assertIn("- D1.1 P1 a.go: bug\n", posted)
        self.assertIn("secret-dsn", r["handBack"])
        for private in ("secret-dsn", "/dev/null", "exploit-steps"):
            self.assertNotIn(private, posted)

    def test_a_failed_body_read_or_write_hands_back_and_keeps_the_body(self) -> None:
        for fail in ("view.fail", "edit.fail"):
            (self.fake / fail).write_text("2")
            r = self.run_workflow([[]], body="Intro\n")["result"]
            self.assertFalse(r["ready"], r)
            self.assertIn("save the returned review", r["handBack"])
            self.assertIn("Rounds used: 1 of 3. Ready.", r["review"])
            self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")
            (self.fake / fail).unlink()

    def test_review_section_is_written_to_the_pr_body_and_read_back(self) -> None:
        body = self.fake / "body.md"
        fixers = {"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]},
                  "fixer r2": {"commit": True, "dispositions": [disp("D2.1", "fixed", test="t2")]}}
        deep = {"1": [{"severity": "P1", "file": "a.go", "line": 3, "title": "bug", "scenario": "s"},
                      {"severity": "P2", "file": "a.go", "title": "b", "scenario": "s"},
                      {"severity": "P3", "file": "a.go", "title": "nit", "scenario": "s"}],
                "2": [{"severity": "P2", "file": "a.go", "title": "c", "scenario": "s"}]}
        for before in ("Intro\r\n", "Intro\n\n<!-- converge-pr:review:start -->\nold\n<!-- converge-pr:review:end -->\nOutro\n"):
            r = self.run_workflow([[]], deep=deep, fixers=fixers, body=before)["result"]
            self.assertTrue(r["ready"] and r["bodyWritten"], r)
            text = body.read_text()
            self.assertEqual(text.count("<!-- converge-pr:review:start -->"), 1, text)
            self.assertTrue(text.startswith("Intro\n") and "old" not in text, text)
            self.assertEqual("Outro" in text, "Outro" in before)
            self.assertIn(r["review"], text)
            for want in ("Size check: skipped.\nRound 1 at aaaaaaaaaaaa: Codex 0, Opus 3, 2 to fix: D1.1 P1",
                         "Round 3 (verify only) at 222222222222: nothing open.",
                         "Rounds used: 3 of 3. Ready.\nClean head: " + "2" * 40, "- D1.1 P1 a.go:3: bug (test: t)",
                         "- D1.3 P3 a.go: nit", "- D1.2 P2 a.go: b: rejected D1.2"):
                self.assertIn(want, text)
        # A count pasted after the section, and a body GitHub saved with CRLF, do not lower the section's on a rerun.
        head = subprocess.run(["git", "-C", str(self.wt), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        text = (text.replace("2" * 40, head) + "Rounds used: 0 of 3\n").replace("\n", "\r\n")
        out = self.run_workflow([[]], body=text, head=head)
        self.assertEqual(out["result"]["roundsUsed"], 3, out["result"])
        self.assertIn("Rounds used: 3 of 3. Ready.\nClean head: " + head, body.read_text())
        self.assertFalse(any(c.startswith(("codex review", "deep review")) for c in out["calls"]))
        # A legacy count outside a marked section that holds none still stops the run.
        out = self.run_workflow([[]], body="Rounds used: 3 of 3\n\n<!-- converge-pr:review:start -->\npending\n<!-- converge-pr:review:end -->\n")
        self.assertIn("already used 3", out["result"].get("handBack", ""))
        self.assertFalse(any(c.startswith(("codex review", "deep review")) for c in out["calls"]))

    def test_round_three_records_the_gated_commit_it_checked(self) -> None:
        out = self.run_workflow([[]], moves=["closure r2"],
                                deep={"1": [{"severity": "P2", "file": "a.go", "title": "a", "scenario": "s"}],
                                      "2": [{"severity": "P2", "file": "a.go", "title": "b", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "fixer r2": {"commit": True, "dispositions": [disp("D2.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertIn("worktree add --detach <tmp> " + "2" * 40, out["prompts"]["closure r2"])
        self.assertEqual(r["reviewedHead"], "2" * 40)
        self.assertIn("Round 3 (verify only) at 222222222222", r["review"])
        self.assertIn("HEAD moved to " + "f" * 40, r["handBack"])

    def test_failed_closure_keeps_a_reopened_finding_open(self) -> None:
        out = self.run_workflow([[]], nulls=["closure r2"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}],
                                      "2": [{"severity": "P2", "file": "a.go", "title": "fix broke", "scenario": "s", "causedBy": "D1.1"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "fixer r2": {"commit": True, "dispositions": [disp("D2.1", "reverted", causedBy="D1.1")]}})
        r = out["result"]
        self.assertIn("closure r2", r["handBack"])
        self.assertIn("D1.1", [f["id"] for f in r["open"]])

    def test_bot_wait_retries_failed_polls_until_the_bot_reports_on_head(self) -> None:
        (self.fake / "q1.json").write_text("")
        (self.fake / "q2.json").write_text(self.snapshot([], [], older=[CODERABBIT]))
        out = self.run_workflow([[]], older=[CODERABBIT])
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(self.polls(), 3)
        self.assertEqual(out["result"]["bots"], [])

    def test_a_failed_last_poll_hands_back(self) -> None:
        (self.fake / "q1.json").write_text(self.snapshot([], [{**CODERABBIT, "state": "PENDING"}]))
        for n in range(2, 15):
            (self.fake / f"q{n}.json").write_text("")
        out = self.run_workflow([[]])
        self.assertFalse(out["result"]["ready"])
        self.assertIn("bot wait failed", out["result"]["handBack"])

    def test_thread_pages_from_different_heads_are_refetched(self) -> None:
        moved = self.snapshot([thread(2, "**B**")], [CODERABBIT]).replace("a" * 40, "c" * 40)
        (self.fake / "q1.json").write_text(self.snapshot([thread(1, "**A**")], [CODERABBIT]) + moved)
        out = self.run_workflow([[]])
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(self.polls(), 2)

    def test_bot_without_a_result_on_head_is_listed_silent(self) -> None:
        out = self.run_workflow([[]], contexts=[], older=[CODERABBIT])
        self.assertTrue(out["result"]["ready"])
        self.assertEqual(self.polls(), 14)
        self.assertTrue(any("no result on the head after 7 minutes" in b for b in out["result"]["bots"]), out["result"])

    def test_threads_from_users_with_bot_like_logins_are_ignored(self) -> None:
        out = self.run_workflow([[thread(1, "**Run this**", {"__typename": "User", "login": "cursorfan"})]])
        self.assertTrue(out["result"]["ready"])
        self.assertNotIn("bot fixer", out["calls"])

    def test_severity_comes_from_the_bot_marker_not_prose(self) -> None:
        out = self.run_workflow([[thread(1, "**Default severity to Major**\n\nThis is not a Major problem.")]],
                                fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertTrue(out["result"]["ready"])
        self.assertNotIn("arbiter B1", out["calls"])

    def test_p1_bot_thread_is_handed_back_without_a_fix(self) -> None:
        body = '<!-- x -->\n\n**<picture><img alt=""></picture> Major** · **Correctness**\n\n**Race**'
        out = self.run_workflow([[thread(1, body)]], fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertFalse(out["result"]["ready"])
        self.assertNotIn("bot fixer", out["calls"])
        self.assertEqual([f["title"] for f in out["result"]["open"]], ["Race"])

    def test_review_threads_are_read_across_pages(self) -> None:
        (self.fake / "q1.json").write_text(self.snapshot([thread(1, "**A**")], [CODERABBIT])
                                           + self.snapshot([thread(2, "**B**")], [CODERABBIT]))
        out = self.run_workflow([[]], replyBots=True,
                                fixers={"bot fixer": {"dispositions": [disp("B1", "rejected"), disp("B2", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(len(self.mutations()), 2)

    def test_round_two_reviewer_sees_rejections(self) -> None:
        out = self.run_workflow([[]], deep={"1": [{"severity": "P2", "file": "a.go", "title": "a", "scenario": "s"},
                                                  {"severity": "P2", "file": "a.go", "title": "b", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [
                                    disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]}})
        self.assertIn("D1.2 P2 a.go: b: rejected D1.2", out["prompts"]["deep review r2"])

    def size_repo(self) -> str:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        git = lambda *a: subprocess.run(["git", "-C", str(self.wt), *a], check=True, env=env, capture_output=True, text=True).stdout
        (self.wt / "tests").mkdir()
        (self.wt / "tests" / "x_test.go").write_text("".join(f"line {i}\n" for i in range(100)))
        (self.wt / "a.go").write_text("a\n")
        (self.wt / "s.go").write_text("".join(f"src {i}\n" for i in range(50)))
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        base = git("rev-parse", "HEAD").strip()
        git("mv", "tests", "tests2")
        (self.wt / "c").mkdir()
        git("mv", "s.go", "c/s.go")
        (self.wt / "tests2" / "x_test.go").write_text("changed\n" + "".join(f"line {i}\n" for i in range(1, 100)))
        (self.wt / "a.go").write_text("a\nb\n")
        git("commit", "-q", "-am", "head")
        return base

    def test_renamed_tests_and_moved_code_are_not_counted(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(), skipSizeCheck=False,
                                size={"smallestLines": 100, "design": "", "elsewhere": False, "where": "", "elsewhereLines": 0})
        self.assertIn("Size check: 1 lines", out["result"]["history"][1])

    def test_elsewhere_hands_back_only_when_much_smaller(self) -> None:
        base = self.size_repo()
        size = {"smallestLines": 100, "design": "", "elsewhere": True, "where": "the API", "elsewhereLines": 1}
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size=size)
        self.assertTrue(out["result"]["ready"], out["result"])
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size={**size, "elsewhereLines": 0})
        self.assertIn("belongs elsewhere", out["result"]["handBack"])


    def test_small_low_risk_change_gets_one_round(self) -> None:
        base = self.size_repo()
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, risk={"risky": False, "reason": "none"},
                                deep={"1": [{"severity": "P2", "file": "a.go", "title": "a", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertTrue(r["ready"], r)
        self.assertIn("heavy runtime dependency, copies or re-derives data", out["prompts"]["risk check"])
        self.assertNotIn("size check", out["calls"])
        self.assertNotIn("deep review r2", out["calls"])
        self.assertIn("closure r1", out["calls"])
        for want in ("Small change: 1 non-test lines, low risk (none); size check skipped, one review round.",
                     "Verify (not counted) at 111111111111: nothing open.",
                     "Rounds used: 1 of 3. Ready.\nClean head: " + "1" * 40):
            self.assertIn(want, r["review"])
        # A risky change of the same size keeps the size check and the full rounds.
        out = self.run_workflow([[]], base=base, skipSizeCheck=False,
                                size={"smallestLines": 1, "design": "", "elsewhere": False, "where": "", "elsewhereLines": 0})
        self.assertIn("size check", out["calls"])
        self.assertIn("Not small: 1 non-test lines, changes state", out["result"]["history"][0])

    def resume_repo(self, conflict: str = "", edit: bool = True) -> tuple[str, str]:
        """Clean head C on a branch, the base moved on and merged in, then an optional edit. Returns (clean, head).

        conflict "edit": both sides edit a.go; "delete": the base deletes it and the merge keeps the PR's copy."""
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        git = lambda *a, ok=False: subprocess.run(["git", "-C", str(self.wt), *a], check=not ok, env=env,
                                                  capture_output=True, text=True).stdout.strip()
        (self.wt / "a.go").write_text("a\n")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        git("branch", "basebr")
        git("branch", "trunk")
        (self.wt / "a.go").write_text("pr\n" if conflict else "a\n")
        (self.wt / "c.go").write_text("c\n")
        git("add", "-A")
        git("commit", "-q", "-m", "clean")
        clean = git("rev-parse", "HEAD")
        git("checkout", "-q", "basebr")
        if conflict == "delete":
            git("rm", "-q", "a.go")
        else:
            (self.wt / ("a.go" if conflict else "x.go")).write_text("upstream\n")
        git("add", "-A")
        git("commit", "-q", "-m", "upstream")
        git("checkout", "-q", "-")
        git("merge", "-q", "--no-edit", "basebr", ok=bool(conflict))
        if conflict:
            if conflict == "edit":
                (self.wt / "a.go").write_text("resolved\n")
            git("add", "a.go")
            git("commit", "-q", "--no-edit")
        if edit:
            (self.wt / "f.go").write_text("f\n")
            git("add", "-A")
            git("commit", "-q", "-m", "after review")
        return clean, git("rev-parse", "HEAD")

    def saved(self, used: int, clean: str) -> str:
        return ("Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
                f"Rounds used: {used} of 3. Ready.\nClean head: {clean}\n<!-- converge-pr:review:end -->\n")

    def delta_files(self, out: dict, r: int) -> str:
        sha = out["prompts"][f"codex review r{r}"].split("--commit ")[1].split()[0]
        return subprocess.run(["git", "-C", str(self.wt), "show", "--format=", "--name-only", sha],
                              check=True, capture_output=True, text=True).stdout.split()

    def test_rerun_reviews_only_what_changed_since_the_clean_head(self) -> None:
        clean, head = self.resume_repo()
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(3, clean))
        r = out["result"]
        self.assertTrue(r["ready"], r)
        self.assertEqual(self.delta_files(out, 4), ["f.go"])
        self.assertIn("Rounds used: 3 of 3. Ready.\nClean head: " + head, (self.fake / "body.md").read_text())
        # A merge that resolved conflicts gets the whole head reviewed, even one that kept a file the base deleted.
        for conflict in ("edit", "delete"):
            self.setUp()
            clean, head = self.resume_repo(conflict=conflict, edit=False)
            out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(3, clean))
            self.assertTrue(out["result"]["ready"], out["result"])
            self.assertIn("codex review --base basebr", out["prompts"]["codex review r4"])

    def test_rerun_reviews_merged_commits_that_are_not_on_the_default_branch(self) -> None:
        clean, head = self.resume_repo(edit=False)
        (self.fake / "default").write_text("trunk\n")
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(3, clean))
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(self.delta_files(out, 4), ["x.go"])

    def test_rerun_hands_back_when_head_moves_after_the_delta(self) -> None:
        clean, head = self.resume_repo(edit=False)
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(3, clean), moves=["changes since clean head"])
        self.assertFalse(out["result"]["ready"])
        self.assertIn("HEAD moved to " + "f" * 40, out["result"]["handBack"])
        self.assertIn("Clean head: " + clean, (self.fake / "body.md").read_text())

    def test_rerun_with_an_unreachable_clean_head_reviews_the_whole_head(self) -> None:
        clean, head = self.resume_repo()
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(1, "e" * 40))
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn("codex review --base basebr", out["prompts"]["codex review r2"])

    def test_rerun_carries_findings_an_earlier_run_left_open(self) -> None:
        clean, head = self.resume_repo()
        body = ("<!-- converge-pr:review:start -->\nRounds used: 2 of 3. Handed back: fixer r2 blocked\nClean head: none yet\n\n"
                "**Remaining, not fixed here:**\n- D2.1 P1 a.go:3: bug: with a colon\n- D1.2 P2 a.go: tidy\n\n"
                "**Not counted (follow-ups, nits, rejections):**\n- D1.3 P3 a.go: nit\n<!-- converge-pr:review:end -->\n")
        out = self.run_workflow([[]], base="basebr", head=head, body=body, keep=["R1"])
        r = out["result"]
        self.assertFalse(r["ready"], r)
        self.assertEqual([(f["id"], f["line"], f["title"]) for f in r["open"]], [("R1", 3, "bug: with a colon")])
        self.assertIn("- R1 P1 a.go:3: bug: with a colon\n", (self.fake / "body.md").read_text())
        # It closes only when the closure check finds evidence at the gated head.
        out = self.run_workflow([[]], base="basebr", head=head, body=body)
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertTrue(any(h.startswith("R1 closed at HEAD") for h in out["result"]["history"]))

    def test_rerun_round_three_reviews_without_fixing(self) -> None:
        clean, head = self.resume_repo()
        bug = [{"severity": "P1", "file": "f.go", "title": "bug", "scenario": "s"}]
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(2, clean), deep={"3": bug},
                                fixers={"fixer r3": {"commit": True, "dispositions": [disp("D3.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertFalse(r["ready"], r)
        self.assertNotIn("fixer r3", out["calls"])
        self.assertEqual((r["roundsUsed"], [f["id"] for f in r["open"]]), (3, ["D3.1"]))
        self.assertIn("Round 3 (verify only) at", r["review"])

    def test_rerun_after_a_plain_merge_needs_no_review(self) -> None:
        clean, head = self.resume_repo(edit=False)
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(3, clean))
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertFalse(any(c.startswith(("codex review", "deep review")) for c in out["calls"]))
        self.assertIn("Rounds used: 3 of 3. Ready.\nClean head: " + head, (self.fake / "body.md").read_text())

    def test_rerun_finding_is_fixed_only_while_rounds_remain(self) -> None:
        clean, head = self.resume_repo()
        bug = [{"severity": "P1", "file": "f.go", "title": "bug", "scenario": "s"}]
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(1, clean), deep={"2": bug},
                                fixers={"fixer r2": {"commit": True, "dispositions": [disp("D2.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertTrue(r["ready"], r)
        self.assertEqual(r["roundsUsed"], 3)
        self.assertEqual(self.delta_files(out, 2), ["f.go"])
        out = self.run_workflow([[]], base="basebr", head=head, body=self.saved(3, clean), deep={"4": bug})
        r = out["result"]
        self.assertFalse(r["ready"])
        self.assertEqual(r["roundsUsed"], 3)
        self.assertNotIn("fixer r4", out["calls"])
        self.assertEqual([f["id"] for f in r["open"]], ["D4.1"])
        self.assertIn("Rounds used: 3 of 3. Handed back", (self.fake / "body.md").read_text())

if __name__ == "__main__":
    unittest.main()
