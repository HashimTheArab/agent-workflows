"""Runs the converge-pr workflow's bot phase with stub agents and a fake gh; real git, jq and bash."""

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

# Shell steps the bot phase depends on run for real; every other agent returns a scripted answer.
HARNESS = r"""
const fs = require('fs'), path = require('path'), { spawnSync } = require('child_process')
const [wf, scenFile] = process.argv.slice(2)
const S = JSON.parse(fs.readFileSync(scenFile, 'utf8'))
const src = fs.readFileSync(wf, 'utf8').replace(/^export const meta/m, 'const meta')
const run = new (async () => {}).constructor('args', 'agent', 'parallel', 'phase', 'log', src)
let head = 'a'.repeat(40), commits = 0
const calls = [], prompts = {}
const shell = (cmd) => {
  const r = spawnSync('/bin/bash', ['-c', cmd], { encoding: 'utf8', env: { ...process.env, PATH: S.path } })
  return { exitCode: r.status, output: ((r.stdout || '') + (r.stderr || '')).slice(-6000) }
}
async function agent(prompt, { label }) {
  calls.push(label)
  prompts[label] = prompt
  const fx = (S.fixers || {})[label]
  if (/^(fetch base|bot wait|read bot threads|reply to bot threads)/.test(label)) {
    const m = label.match(/^bot wait (\d+)/)
    if (m) fs.writeFileSync(path.join(S.fake, 'threads.json'), JSON.stringify({ data: { node: { headRefOid: head, reviewThreads: { nodes: S.threads[m[1] - 1] || [] } } } }))
    const r = shell(prompt.split('\n').slice(2, -1).join('\n'))
    // A model relaying the output may swap two opaque ids.
    if (S.garble && /^read bot threads/.test(label)) r.output = r.output.replace(/PRRT_[12]\b/g, (x) => x === 'PRRT_1' ? 'PRRT_2' : 'PRRT_1')
    return r
  }
  if (label === 'head' || /pushed$/.test(label)) return { exitCode: 0, output: head }
  if (/^gate/.test(label)) return { exitCode: 0, output: S.gateOutput || 'LOG=/dev/null\nEXIT=0' }
  if (/^codex review/.test(label)) return { exitCode: 0, output: 'EXIT=0\nFILE=/dev/null' }
  if (/^convert codex/.test(label)) return { complete: true, findings: [] }
  if (/: exclusions$/.test(label)) return { paths: [] }
  if (/^count lines/.test(label)) return { exitCode: 0, output: '10' }
  if (label === 'size check') return { smallestLines: 10, design: '', elsewhere: '' }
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
  if (/^closure/.test(label)) return { results: [...new Set([...prompt.matchAll(/"id":"([^"]+)"/g)].map((m) => m[1]))].map((id) => ({ id, closed: true, reason: 'ok' })) }
  if (/^arbiter/.test(label)) return { verdict: 'rejection-valid', reason: 'ok' }
  throw new Error(`unexpected agent ${label}`)
}
const parallel = (fns) => Promise.all(fns.map((f) => f()))
run(S.args, agent, parallel, () => {}, () => {})
  .then((result) => ({ result }), (e) => ({ error: String(e.message || e) }))
  .then((out) => console.log(JSON.stringify({ ...out, calls, prompts })))
"""

GH = """#!/bin/sh
case "$1 $2" in
  "pr checks") echo "${MARK-unset}" >> "$FAKE/env.log"; cat "$FAKE/checks.json" ;;
  "pr view") echo PR_ID ;;
  "api graphql") case "$*" in *mutation*) echo "$*" >> "$FAKE/mutations.log"; echo '{}' ;; *) cat "$FAKE/threads.json" ;; esac ;;
esac
"""


def thread(i: int, body: str) -> dict:
    author = {"__typename": "Bot", "login": "coderabbitai"}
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
        self.wt = self.tmp / "wt"
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", str(self.wt)], check=True, env=env)
        for cmd in (["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
                    ["remote", "add", "origin", str(self.wt)]):
            subprocess.run(["git", "-C", str(self.wt), *cmd], check=True, env=env)
        self.checks([{"name": "CodeRabbit", "bucket": "pass", "description": "Review completed"}])

    def checks(self, items: list) -> None:
        (self.fake / "checks.json").write_text(json.dumps(items))

    def mutations(self) -> list[str]:
        log = self.fake / "mutations.log"
        return log.read_text().splitlines() if log.exists() else []

    def run_workflow(self, threads: list, fixers: dict | None = None, deep: dict | None = None,
                     path: str | None = None, garble: bool = False, gate_output: str | None = None, **args) -> dict:
        scen = {
            "args": {"wt": str(self.wt), "base": "origin/HEAD", "pr": "1", "gate": "true", "done": "x",
                     "budget": {"lines": 100}, "skipSizeCheck": True, **args},
            "threads": threads, "fixers": fixers or {}, "deep": deep or {}, "fake": str(self.fake), "garble": garble,
            "gateOutput": gate_output,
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
        self.assertIn("no single exit code", out.get("error", ""))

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
        self.checks([{"name": "CodeRabbit", "bucket": "pass", "description": "Review rate limited"}])
        out = self.run_workflow([[]])
        self.assertTrue(out["result"]["ready"])
        self.assertTrue(any("rate limited" in b for b in out["result"]["bots"]))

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

    def test_env_reaches_shell_steps_and_codex(self) -> None:
        out = self.run_workflow([[]], env={"DOCKER_HOST": "unix:///nonexistent", "MARK": "it's x"})
        self.assertTrue(out["result"]["ready"], out)
        self.assertEqual((self.fake / "env.log").read_text(), "it's x\n")
        self.assertIn("""-c 'shell_environment_policy.set={DOCKER_HOST="unix:///nonexistent",MARK="it'\\''s x"}'""",
                      out["prompts"]["codex review r1"])
        self.assertNotIn("shell_environment_policy", self.run_workflow([[]])["prompts"]["codex review r1"])

    def test_env_reaches_size_check_agents(self) -> None:
        out = self.run_workflow([[]], env={"MARK": "x"}, skipSizeCheck=False)
        self.assertTrue(out["result"]["ready"], out)
        for label in ("count lines: exclusions", "size check"):
            self.assertIn("Start every shell command you run with: export MARK='x';", out["prompts"][label], label)

    def test_missing_jq_fails_before_any_review_round(self) -> None:
        nojq = self.tmp / "nojq"
        nojq.mkdir()
        os.symlink(shutil.which("git"), nojq / "git")
        os.symlink(self.bin / "gh", nojq / "gh")
        out = self.run_workflow([[]], path=str(nojq))
        self.assertIn("error", out)
        self.assertFalse(any(c.startswith(("codex review", "deep review")) for c in out["calls"]))


if __name__ == "__main__":
    unittest.main()
