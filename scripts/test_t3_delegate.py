"""Tests T3 Code provider delegation for scripts/t3-delegate.js, codex-review.js, and converge-pr.js."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from test_converge_pr import SSH
from test_models import CLAUDE, HOST_JUDGE, LAST, PRIMARY, RISKY, SHELL


SCRIPTS = Path(__file__).resolve().parent
T3_MOD = SCRIPTS / "t3-delegate.js"
CODEX_REVIEW = SCRIPTS / "codex-review.js"
CONVERGE_PR = SCRIPTS / "converge-pr.js"

# Fake T3 acp-mcp-call dispatcher driven by JSON files in $FAKE.
FAKE_T3_NODE = """#!/usr/bin/env python3
import fcntl, json, os, re, subprocess, sys, time
from pathlib import Path

fake = Path(os.environ["FAKE"])
def append_jsonl(path, obj):
    with (fake / "io.lock").open("a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        with path.open("a") as f:
            f.write(json.dumps(obj) + "\\n")
            f.flush()

def next_seq():
    with (fake / "io.lock").open("a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        seq_file = fake / "seq"
        n = int(seq_file.read_text()) + 1 if seq_file.exists() and seq_file.read_text().strip() else 1
        seq_file.write_text(str(n))
        return n
# argv: [entrypoint?, "acp-mcp-call", tool_name, json_arg_or_dash]
args = sys.argv[1:]
idx = args.index("acp-mcp-call")
tool = args[idx + 1]
raw_arg = args[idx + 2]
payload = json.loads(sys.stdin.read() if raw_arg == "-" else raw_arg)

def emit(structured, is_error=False):
    out = {"content": [], "structuredContent": structured}
    if is_error:
        out["isError"] = True
        out["content"] = [{"type": "text", "text": str(structured)}]
    print(json.dumps(out))

if tool == "orchestrator_capabilities":
    caps = json.loads((fake / "caps.json").read_text())
    emit(caps)
    sys.exit(0)

if tool == "delegate_task":
    append_jsonl(fake / "t3-calls.jsonl", payload)
    if (fake / "reject-worktree").exists() and payload.get("isolation") == "worktree":
        if (fake / "slow-review").exists():
            time.sleep(float((fake / "slow-review").read_text()))
        msg = (fake / "reject-worktree").read_text().strip()
        emit(msg if msg and msg != "1" else "isolation: worktree requires a git repository", is_error=True)
        sys.exit(0)
    n = next_seq()
    tid = f"task-{n}"
    (fake / f"{tid}.req.json").write_text(json.dumps(payload))
    (fake / f"{tid}.polls").write_text("0")
    if (fake / "slow-start").exists() and payload["role"] == "implementation":
        (fake / "t3-started").write_text(tid)
        time.sleep(0.6)
    if (fake / "slow-review").exists():
        time.sleep(float((fake / "slow-review").read_text()))
    if (fake / "drop-launch-reply").exists():
        msg = (fake / "drop-launch-reply").read_text().strip()
        if msg:
            sys.stderr.write(msg + "\\n")
        sys.exit(1)
    if (fake / "mutate-parent").exists():
        Path("a.go").write_text("formatted")
    if (fake / "mutate-tree").exists():
        m = re.search(r"Work ONLY in ([^\\n]+?)\\. Use ", payload["task"])
        if m:
            Path(m.group(1), "stray.txt").write_text("dirty\\n")
    emit({"taskId": tid, "status": "starting", "workState": "working", "hasPendingChildRuns": False})
    sys.exit(0)

if tool == "task_status":
    tid = payload["taskId"]
    polls_file = fake / f"{tid}.polls"
    polls = int(polls_file.read_text()) + 1
    # A deadline can kill this poll mid-write. Cancellation checks still need a valid count.
    tmp = fake / f"{tid}.polls.{os.getpid()}"
    tmp.write_text(str(polls))
    tmp.replace(polls_file)
    req = json.loads((fake / f"{tid}.req.json").read_text())
    model = req["target"]["model"]
    provider = req["target"]["providerInstanceId"]
    if (fake / "status-rate-limit-impl").exists() and req["role"] == "implementation":
        if polls == 1:
            emit("rate limit 429; retry-after 1s", is_error=True)
            sys.exit(0)
        emit({"taskId": tid, "status": "running", "workState": "working", "hasPendingChildRuns": False})
        sys.exit(0)
    if (fake / "hang").exists():
        (fake / "t3-started").write_text(tid)
        emit({"taskId": tid, "status": "running", "workState": "working", "hasPendingChildRuns": False})
        sys.exit(0)
    if polls < 2:
        emit({"taskId": tid, "status": "running", "workState": "working", "hasPendingChildRuns": False})
        sys.exit(0)
    if (fake / "pending-children-once").exists() and polls == 2:
        emit({
            "taskId": tid, "status": "completed", "latestTerminalStatus": "completed",
            "workState": "result_available", "hasPendingChildRuns": True,
            "providerInstanceId": provider, "model": model, "summary": "{}",
        })
        sys.exit(0)
    if (fake / "slow-status").exists():
        time.sleep(1.2)
    if (fake / f"limit-{model}").exists():
        msg = (fake / f"limit-{model}").read_text().strip()
        if (fake / "limit-once").exists():
            (fake / f"limit-{model}").unlink()
        emit({
            "taskId": tid, "status": "failed", "latestTerminalStatus": "failed",
            "workState": "result_available", "hasPendingChildRuns": False,
            "providerInstanceId": provider, "model": model, "summary": msg,
        })
        sys.exit(0)
    # Determine head SHA from the directory referenced in task prompt.
    m = re.search(r"Work ONLY in ([^\\n]+?)\\. Use ", req["task"])
    cwd = m.group(1) if m else os.getcwd()
    if req["title"] == "converge-pr: fixer r1" and (fake / "fix").exists():
        subprocess.run(["git", "-C", cwd, "commit", "-q", "--allow-empty", "-m", "fix"], check=True)
    if req["title"].startswith("converge-pr: closure") and (fake / "mutate-wt-on-closure").exists():
        m_wt = re.search(r"Verify ([^\\n]+?) without changing it\\.", req["task"])
        if m_wt:
            Path(m_wt.group(1), "stray-closure.txt").write_text("mutated\\n")
    head = subprocess.check_output(["git", "-C", cwd, "rev-parse", "HEAD"], text=True).strip()
    named = fake / "answer-task-titles.json"
    answers = json.loads(named.read_text()) if named.exists() else {}
    if req.get("title") in answers:
        body = json.dumps(answers[req["title"]]).replace("HEAD_SHA", head)
    elif (fake / f"answer-{tid}.json").exists():
        body = (fake / f"answer-{tid}.json").read_text().replace("HEAD_SHA", head)
    elif req.get("title") == "converge-pr: judge r1":
        ids = list(dict.fromkeys(re.findall(r'"id":"([^"]+)"', req["task"])))
        body = json.dumps({"case_action": "proceed", "verdicts": [{"id": i, "verdict": "fix", "reason": "ok"} for i in ids]})
    elif req.get("title") == "converge-pr: deep review r1" and (fake / "answer-deep.json").exists():
        body = (fake / "answer-deep.json").read_text().replace("HEAD_SHA", head)
    elif (fake / f"answer-{model}.json").exists():
        body = (fake / f"answer-{model}.json").read_text().replace("HEAD_SHA", head)
    else:
        body = (fake / "answer.json").read_text().replace("HEAD_SHA", head)
    if (fake / "wrap-markdown").exists():
        body = f"Here is the JSON result:\\n```json\\n{body}\\n```\\nDone."
    executed = (fake / "executed-model-all").read_text().strip() if (fake / "executed-model-all").exists() else ((fake / "executed-model-deep").read_text().strip() if req.get("title") == "converge-pr: deep review r1" and (fake / "executed-model-deep").exists() else None)
    emit({
        "taskId": tid, "status": "completed", "latestTerminalStatus": "completed",
        "workState": "result_available", "hasPendingChildRuns": False,
        "providerInstanceId": provider, "model": model, "executedModel": executed, "summary": body,
    })
    sys.exit(0)

if tool == "task_cancel":
    append_jsonl(fake / "t3-cancels.jsonl", payload)
    if (fake / "ambiguous-cancel").exists():
        emit({"taskId": payload["taskId"]})
        sys.exit(0)
    if (fake / "fail-cancel").exists():
        emit({"taskId": payload["taskId"], "cancelled": False})
        sys.exit(0)
    emit({"taskId": payload["taskId"], "cancelled": True})
    sys.exit(0)

emit(f"unknown tool {tool}", is_error=True)
sys.exit(1)
"""

DEFAULT_CAPS = {
    "providers": [
        {
            "providerInstanceId": "codex",
            "driverKind": "codex",
            "canRunChildTask": False,
            "models": [],
            "constraints": ["Provider instance is disabled."],
        },
        {
            "providerInstanceId": "codexProxy",
            "driverKind": "codex",
            "canRunChildTask": True,
            "models": [
                {"id": HOST_JUDGE["id"], "options": [{"id": "reasoningEffort", "values": ["low", "medium", "high"]}]},
                {"id": PRIMARY["id"], "options": [{"id": "reasoningEffort", "values": ["low", "medium", "high"]}]},
            ],
        },
        {
            "providerInstanceId": "claudeAgent",
            "driverKind": "claudeAgent",
            "canRunChildTask": False,
            "models": [],
            "constraints": ["Provider instance is disabled."],
        },
        {
            "providerInstanceId": "claudeProxy",
            "driverKind": "claudeAgent",
            "canRunChildTask": True,
            "models": [
                {"id": CLAUDE["id"], "options": [{"id": "effort", "values": ["low", "medium", "high"]}]},
                {"id": SHELL["id"], "options": [{"id": "effort", "values": ["low", "medium", "high"]}]},
            ],
        },
        {
            "providerInstanceId": "antigravity",
            "driverKind": "antigravity",
            "canRunChildTask": True,
            "models": [
                {"id": CLAUDE["id"], "options": [{"id": "thought_level", "values": ["low", "medium", "high"]}]},
            ],
        },
    ]
}

FAIL_IF_CALLED_CLI = """#!/bin/sh
echo "standalone CLI should not have been called: $0 $*" >> "$FAKE/cli-called"
exit 99
"""

GH = """#!/bin/sh
case "$*" in
  *"api "*"-X PATCH"*)
    jq -j .body > "$FAKE/body.md" ;;
  "api "*)
    f=""; prev=""; for a in "$@"; do [ "$prev" != "--jq" ] || f="$a"; prev="$a"; done
    jq -n --rawfile b "$FAKE/body.md" --arg h "$(cat "$FAKE/prhead")" --arg o "$(cat "$FAKE/prbase")" \\
      '{body: $b, head: {sha: $h}, base: {sha: $o}}' |
      if [ -n "$f" ]; then jq -r "$f"; else cat; fi ;;
  *) echo "unexpected gh call: $*" >&2; exit 99 ;;
esac
"""


@unittest.skipUnless(shutil.which("node") and shutil.which("jq") and shutil.which("git"), "needs node, jq and git")
class T3DelegateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.fake_t3 = self.bin / "fake-t3-node"
        self.fake_t3.write_text(FAKE_T3_NODE)
        self.fake_t3.chmod(0o755)
        for name, text in (("codex", FAIL_IF_CALLED_CLI), ("claude", FAIL_IF_CALLED_CLI), ("gh", GH)):
            p = self.bin / name
            p.write_text(text)
            p.chmod(0o755)
        (self.fake / "caps.json").write_text(json.dumps(DEFAULT_CAPS))
        (self.fake / "body.md").write_text("Intro\n")
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        self.env = {
            **base_env,
            "AGENT_WORKFLOWS_NO_T3": "0",
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE": str(self.fake),
            "T3_ACP_MCP_NODE": str(self.fake_t3),
            "T3_ACP_MCP_ENDPOINT": "http://127.0.0.1:1",
            "T3_ACP_MCP_AUTHORIZATION": "test-token",
            "T3_DELEGATE_POLL_MS": "20",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        }
        self.wt = self.tmp / "wt"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.tmp / "up.git")], check=True, env=self.env)
        subprocess.run(["git", "clone", "-q", str(self.tmp / "up.git"), str(self.wt)], check=True, env=self.env, capture_output=True)
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.git("push", "-q", "origin", "main")
        self.base = self.git("rev-parse", "HEAD")
        (self.fake / "prbase").write_text(self.base)
        (self.wt / "a.go").write_text("a\n")
        self.head = self.commit("change")
        (self.fake / "answer.json").write_text(json.dumps({
            "head": "HEAD_SHA", "risky": False, "risk": "none", "evidence": ["checked a.go"], "findings": [],
        }))

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.wt), *args], check=True, env=self.env, capture_output=True, text=True).stdout.strip()

    def commit(self, msg: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        self.git("push", "-q", "origin", "main")
        head = self.git("rev-parse", "HEAD")
        (self.fake / "prhead").write_text(head)
        return head

    def t3_calls(self) -> list[dict]:
        p = self.fake / "t3-calls.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def t3_cancels(self) -> list[dict]:
        p = self.fake / "t3-cancels.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def test_resolve_target_and_extract_json(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
const caps = {json.dumps(DEFAULT_CAPS)}
const sol = t3.resolveTarget(caps, {{ driverKinds: ['codex'], model: {json.dumps(PRIMARY["id"])}, effort: 'high' }})
const opus = t3.resolveTarget(caps, {{ driverKinds: ['claudeAgent'], model: {json.dumps(CLAUDE["id"])}, effort: 'high', allowAnyDriver: true }})
const noClaude = {{ providers: caps.providers.filter(p => p.providerInstanceId !== 'claudeProxy') }}
const opusFallback = t3.resolveTarget(noClaude, {{ driverKinds: ['claudeAgent'], model: {json.dumps(CLAUDE["id"])}, effort: 'high', allowAnyDriver: true }})
const extracted = t3.extractJson('Note {{bad}}\\n```json\\n{{"ok":true,"n":2}}\\n```', v => v.ok === true)
console.log(JSON.stringify({{ sol, opus, opusFallback, extracted }}))
"""
        r = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        out = json.loads(r.stdout)
        self.assertEqual(out["sol"], {"providerInstanceId": "codexProxy", "driverKind": "codex", "model": PRIMARY["id"], "options": {"reasoningEffort": "high"}})
        self.assertEqual(out["opus"], {"providerInstanceId": "claudeProxy", "driverKind": "claudeAgent", "model": CLAUDE["id"], "options": {"effort": "high"}})
        self.assertEqual(out["opusFallback"], {"providerInstanceId": "antigravity", "driverKind": "antigravity", "model": CLAUDE["id"], "options": {"thought_level": "high"}})
        self.assertEqual(out["extracted"], {"ok": True, "n": 2})

    def test_allowed_models_refuse_before_delegating(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
;(async () => {{
  const out = []
  for (const model of {json.dumps([PRIMARY["id"], RISKY["id"]])}) {{
    out.push(await t3.runTaskAsync({{ target: {{ providerInstanceId: 'p', model, options: {{}} }}, prompt: 'x', cwd: process.cwd(), schema: {{ type: 'object' }} }}))
  }}
  console.log(JSON.stringify(out))
}})()
"""
        # (allowlist, Sol runs, Opus runs): keys, exact IDs, no lock, and typos/blanks/trailing commas that must not open the lock.
        for allowed, sol, opus in (("opus", False, True), (RISKY["id"], False, True), (" sol , opus ", True, True), ("", True, True), ("opsu", False, False), ("opus,", False, False), (",opus", False, False), (",", False, False), ("   ", False, False)):
            with self.subTest(allowed=allowed):
                (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
                r = subprocess.run(["node", "-e", script], cwd=self.wt, env={**self.env, "AGENT_WORKFLOWS_ALLOWED_MODELS": allowed}, capture_output=True, text=True, check=True)
                results = json.loads(r.stdout)
                self.assertEqual([v["ok"] for v in results], [sol, opus])
                self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [m["id"] for m, ok in ((PRIMARY, sol), (RISKY, opus)) if ok])
                for v in (v for v in results if not v["ok"]):
                    self.assertEqual((v["rejected"], v["settled"]), (True, True))
                    self.assertTrue("allowed models" in v["error"] or "allowlist" in v["error"], v["error"])

    def test_omitted_models_do_not_claim_an_unlisted_model(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
const caps = {json.dumps(DEFAULT_CAPS)}
caps.providers[1].omittedModels = 10
caps.providers[3].omittedModels = 10
caps.providers[3].models = []
const missing = t3.resolveTarget(caps, {{ driverKinds: ['codex'], model: 'missing' }})
const opus = t3.resolveTarget(caps, {{ driverKinds: ['claudeAgent'], model: {json.dumps(CLAUDE["id"])}, allowAnyDriver: true }})
console.log(JSON.stringify([missing, opus.providerInstanceId]))
"""
        self.assertEqual(json.loads(subprocess.check_output(["node", "-e", script])), [None, "antigravity"])

    def test_effort_respects_explicit_choices(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
const caps = {json.dumps(DEFAULT_CAPS)}
console.log(JSON.stringify(caps.providers.filter(p => p.canRunChildTask).map(p =>
  t3.resolveTarget(caps, {{ driverKinds: [p.driverKind], model: p.models[0].id, effort: 'xhigh' }}).options)))
"""
        self.assertEqual(json.loads(subprocess.check_output(["node", "-e", script])), [{}, {}, {}])

    def test_invalid_finding_cannot_clear_last_review(self) -> None:
        prior = f"<!-- converge-pr:review:start -->\nCodex reviewed {self.base} against {self.base}: 1 findings, 1 counted.\nRounds used: 1 of 3.\n<!-- converge-pr:review:end -->\n"
        (self.fake / "body.md").write_text(prior)
        answer = json.loads((self.fake / "answer.json").read_text())
        answer["findings"] = [{"correctness": False, "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}]
        (self.fake / "answer.json").write_text(json.dumps(answer))
        r = subprocess.run(["node", str(CODEX_REVIEW), self.base, "--done", "one", "--pr", "1", "--last"],
                           cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), prior)

    def test_invalid_final_review_supersedes_clean_draft(self) -> None:
        draft = (self.fake / "answer.json").read_text()
        invalid = json.loads(draft)
        invalid["findings"] = [{"correctness": True, "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}]
        (self.fake / "answer.json").write_text(f"Draft\n```json\n{draft}\n```\nFinal\n{json.dumps(invalid)}")
        r = subprocess.run(["node", str(CODEX_REVIEW), self.base, "--done", "one", "--pr", "1"],
                           cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")

    def test_final_json_fence_cannot_reuse_a_draft(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
const draft = '```json\\n{{"ok":true}}\\n```\\n'
console.log(JSON.stringify(['null', '[]', '{{"ok":false}}', '{{', 'invalid'].map(final =>
  t3.extractJson(draft + '```json\\n' + final + '\\n```', v => v.ok === true))))
"""
        self.assertEqual(json.loads(subprocess.check_output(["node", "-e", script])), [None] * 5)

    def test_nested_schema_rejects_extra_keys_and_invalid_enum(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
const schema = {{type: 'array', items: {{type: 'object', additionalProperties: false,
  required: ['severity'], properties: {{severity: {{type: 'string', enum: ['P1']}}}}}}}}
console.log(JSON.stringify([{{severity: 'P1'}}, {{severity: 'P1', extra: 1}}, {{severity: 'P4'}}, {{}}]
  .map(v => t3.matchesSchema([v], schema))))
"""
        self.assertEqual(json.loads(subprocess.check_output(["node", "-e", script])), [True, False, False, False])

    def test_codex_review_routes_sol_through_codex_proxy_and_records_pr(self) -> None:
        (self.fake / "wrap-markdown").write_text("1")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one", "--pr", "1"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.fake / "cli-called").exists())
        calls = self.t3_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["target"], {
            "providerInstanceId": "codexProxy",
            "model": PRIMARY["id"],
            "options": {"reasoningEffort": PRIMARY["effort"]},
        })
        self.assertEqual(calls[0]["role"], "review")
        v = json.loads(r.stdout)
        self.assertEqual(v["reviewer"], f"Codex ({PRIMARY['id']}, {PRIMARY['effort']})")
        self.assertEqual(v["head"], self.head)
        self.assertIn(f"Clean head: {self.head} from {self.base}", (self.fake / "body.md").read_text())

    def test_codex_review_falls_back_from_codex_proxy_to_claude_proxy_on_usage_limit(self) -> None:
        (self.fake / f"limit-{PRIMARY['id']}").write_text("You've hit your usage limit.")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.fake / "cli-called").exists())
        calls = self.t3_calls()
        self.assertEqual([c["target"]["providerInstanceId"] for c in calls], ["codexProxy", "claudeProxy"])
        self.assertEqual([c["target"]["model"] for c in calls], [PRIMARY["id"], CLAUDE["id"]])
        v = json.loads(r.stdout)
        self.assertEqual(v["reviewer"], f"{CLAUDE['label']} ({CLAUDE['effort']}; Codex was over its usage limit)")

    def test_one_second_approach_polls_with_default_interval(self) -> None:
        del self.env["T3_DELEGATE_POLL_MS"]
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "ok"}))
        r = subprocess.run(["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--done", "brief"],
                           cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["approach"], "ok")
        self.assertFalse(self.t3_cancels())

    def test_slow_launch_deadline_cancels_late_task(self) -> None:
        (self.fake / "slow-review").write_text("1.5")
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
const start = Date.now()
t3.runTaskAsync({{ target: {{}}, prompt: 'check', schema: {{}}, timeoutMs: 1000 }}).then(r =>
  console.log(JSON.stringify([r.status, Date.now() - start])))
"""
        r = subprocess.run(["node", "-e", script], cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(r.returncode, 0, r.stderr)
        status, elapsed = json.loads(r.stdout)
        self.assertEqual(status, "timed_out")
        self.assertLess(elapsed, 1400)
        self.assertEqual(self.t3_cancels(), [{"taskId": "task-1", "reason": "timed out"}])

    def test_approach_returns_before_late_launch_cleanup(self) -> None:
        self.addCleanup(self.wait_for_review_workers, "approach-review")
        (self.fake / "slow-review").write_text("4")
        r = subprocess.run(["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--done", "brief"],
                           cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=4)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("timed out after 1s", r.stderr)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self.t3_cancels():
            time.sleep(0.05)
        self.assertEqual(self.t3_cancels(), [{"taskId": "task-1", "reason": "timed out"}])

    def test_approach_check_cancels_t3_task_on_timeout(self) -> None:
        (self.fake / "hang").write_text("1")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 3)
        self.assertIn("timed out after 1s", r.stderr)
        cancels = self.t3_cancels()
        self.assertEqual(len(cancels), 1)
        self.assertEqual(cancels[0]["reason"], "timed out")

    def test_late_completed_approach_is_cancelled(self) -> None:
        (self.fake / "slow-status").touch()
        (self.fake / "answer.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "too late"}))
        r = subprocess.run(["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--done", "brief"],
                           cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("timed out after 1s", r.stderr)
        self.assertEqual(self.t3_cancels(), [{"taskId": "task-1", "reason": "timed out"}])

    def test_approach_check_uses_strict_usage_limit_fallback_under_t3(self) -> None:
        (self.fake / f"answer-{LAST['id']}.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Keep it small."}))
        # Generic 429 must NOT trigger Astra fallback under --approach.
        (self.fake / f"limit-{RISKY['id']}").write_text("API Error: 429 Too Many Requests")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 3)
        self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [RISKY["id"]])
        # Strict usage-limit notice DOES fall back to Astra.
        (self.fake / f"limit-{RISKY['id']}").write_text("You've hit your limit · resets 7pm (UTC)")
        r2 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--done", "brief 2"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        v = json.loads(r2.stdout)
        self.assertEqual(v["reviewer"], f"Codex ({LAST['id']}, {LAST['effort']}, Opus was over its usage limit)")
        self.assertEqual(v["approach"], "Keep it small.")

    def test_parent_edit_invalidates_review(self) -> None:
        (self.fake / "mutate-parent").touch()
        r = subprocess.run(["node", str(CODEX_REVIEW), self.base, "--done", "one", "--pr", "1"],
                           cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")
        self.assertEqual((self.wt / "a.go").read_text(), "formatted")
        self.assertEqual(self.t3_calls()[0]["isolation"], "worktree")

    def test_mutated_detached_tree_is_not_reused_as_idle(self) -> None:
        (self.fake / "mutate-tree").write_text("1")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one", "--pr", "1"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")
        self.assertFalse((self.wt / ".git" / "codex-review-idle").exists())

    def prepare_workflow(self) -> dict:
        self.git("checkout", "-q", "-b", "work", self.base)
        (self.wt / "b.go").write_text("b\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "pr change")
        self.git("push", "-q", "-u", "origin", "work")
        self.git("push", "-q", "--force", "origin", f"{self.base}:refs/heads/main")
        self.git("fetch", "-q", "origin", "main")
        pr_head = self.git("rev-parse", "HEAD")
        # Publishing requires a push URL on the PR's host, so serve up.git as the PR's repository.
        (self.fake / "origin").write_text(str(self.tmp / "up.git"))
        (self.bin / "ssh").write_text(SSH)
        (self.bin / "ssh").chmod(0o755)
        self.git("remote", "set-url", "origin", "git@github.com:o/r.git")
        self.env["GIT_SSH_COMMAND"] = "ssh"
        self.git("config", f"url.{self.tmp}/up.git.insteadOf", "https://github.com/o/r")
        upstream = shlex.quote(str(self.tmp / "up.git"))
        # Fake gh matching converge-pr's pr view / repo view / graphql calls.
        (self.fake / "threads.json").write_text(json.dumps({
            "data": {"node": {"headRefOid": pr_head, "commits": {"nodes": [{"commit": {"oid": pr_head, "statusCheckRollup": {"contexts": {"nodes": []}}}}]}, "reviewThreads": {"nodes": []}}}
        }))
        (self.bin / "gh").write_text(f"""#!/bin/sh
case "$1 $2" in
  "pr view")
    case "$*" in
      *url*) echo https://github.com/o/r/pull/1 ;;
      *headRefName*) echo work ;;
      *isCrossRepository*) echo false ;;
      *headRepository*) echo REPO_ID ;;
      *headRefOid*baseRefOid*) echo "{pr_head} main {self.base}" ;;
      *headRefOid*baseRefName*) echo "{pr_head} main" ;;
      *headRefOid*) echo "{pr_head}" ;;
      *baseRefName*) echo main ;;
      *baseRefOid*) echo "{self.base}" ;;
      *body*) cat "$FAKE/body.md" ;;
      *) echo PR_ID ;;
    esac ;;
  "pr edit") cp "$5" "$FAKE/body.md" ;;
  "api -X") jq -j .body > "$FAKE/body.md"; date -u +%Y-%m-%dT%H:%M:%SZ ;;
  "api -i") : ;;
  "api repos/"*/compare/*) range="${{2##*/compare/}}"; range="${{range%%[?]*}}"
    git -C {upstream} merge-base "${{range%%...*}}" "${{range##*...}}" ;;
  "api repos/"*/pulls/*)
    h="$(git -C {upstream} rev-parse refs/heads/work)"
    f=""; prev=""; for a in "$@"; do [ "$prev" != "--jq" ] || f="$a"; prev="$a"; done
    jq -n --arg url "https://github.com/o/r/pull/1" --arg h "$h" --arg b "{self.base}" \\
      --arg body "$(cat "$FAKE/body.md" 2>/dev/null)" \\
      '{{html_url: $url, node_id: "PR_ID", body: $body, base: {{ref: "main", sha: $b, repo: {{full_name: "o/r"}}}},
        head: {{ref: "work", sha: $h, repo: {{full_name: "o/r", node_id: "REPO_ID"}}}}}}' |
      if [ -n "$f" ]; then jq -r "$f"; else cat; fi ;;
  "api repos/"*) echo '{{"node_id":"REPO_ID","default_branch":"main"}}' ;;
  "api graphql")
    h="$(git -C {upstream} rev-parse refs/heads/work)"
    jq --arg h "$h" '.data.node.headRefOid = $h | .data.node.commits.nodes[-1].commit.oid = $h | [.]' "$FAKE/threads.json" ;;
esac
""")
        (self.bin / "gh").chmod(0o755)
        return {"wt": str(self.wt), "base": "main", "pr": 1, "gate": "true", "done": "outcome one", "deep": True}

    def without_clis(self) -> None:
        for name in ("codex", "claude"):
            (self.bin / name).unlink()
        for name in ("node", "jq", "git", "python3", "perl", "bash", "sh", "awk", "cat", "cmp", "cp", "cut", "date",
                     "find", "grep", "head", "mktemp", "mv", "paste", "rm", "sed", "sort", "tail", "touch", "tr", "wc", "sleep"):
            (self.bin / name).symlink_to(shutil.which(name))
        self.env["PATH"] = str(self.bin)
        self.assertIsNone(shutil.which("codex", path=self.env["PATH"]))

    def require_fix(self) -> dict:
        args = self.prepare_workflow()
        args["deep"] = False
        answer = json.loads((self.fake / "answer.json").read_text())
        answer["findings"] = [{"severity": "P1", "correctness": True, "file": "b.go", "line": 1, "title": "bug", "scenario": "s"}]
        (self.fake / "answer.json").write_text(json.dumps(answer))
        return args

    def test_closure_can_use_a_throwaway_worktree(self) -> None:
        args = self.require_fix()
        (self.fake / "fix").touch()
        # task-1 is primary review, task-2 is pre-fix judge r1.
        (self.fake / "answer-task-3.json").write_text(json.dumps({
            "outcome": "done", "reason": "", "head": "HEAD_SHA",
            "dispositions": [{"id": "C1.1", "action": "fixed", "correctness": True, "test": "true", "reason": "fixed"}],
        }))
        (self.fake / "answer-task-4.json").write_text(json.dumps({
            "head": "HEAD_SHA", "preserved": False, "evidence": ["stop before publishing"], "results": [],
        }))
        (self.fake / "answer-task-5.json").write_text(json.dumps({
            "outcome": "done", "reason": "", "head": "HEAD_SHA",
            "dispositions": [{"id": "C1.1", "action": "fixed", "correctness": True, "test": "true", "reason": "fixed"}],
        }))
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertIn("stop before publishing", r.stdout, r.stderr)
        review, judge, fixer, closure, repair = self.t3_calls()
        self.assertEqual((judge["target"]["providerInstanceId"], judge["target"]["model"]), ("claudeProxy", RISKY["id"]))
        self.assertEqual((fixer["target"]["providerInstanceId"], fixer["target"]["model"]), ("claudeProxy", RISKY["id"]))
        self.assertEqual((repair["target"]["providerInstanceId"], repair["target"]["model"]), ("claudeProxy", RISKY["id"]))
        self.assertEqual((closure["target"]["providerInstanceId"], closure["target"]["model"]), ("claudeProxy", RISKY["id"]))
        self.assertIn("Work ONLY in", review["task"])
        self.assertIn("Work ONLY in", fixer["task"])
        self.assertIn("Work ONLY in", repair["task"])
        self.assertNotIn("Work ONLY in", closure["task"])
        self.assertIn("Never edit, commit or push there", closure["task"])
        self.assertIn("worktree add --detach", closure["task"])

    def test_missing_sol_fails_preflight_without_writing_body(self) -> None:
        args = self.prepare_workflow()
        self.without_clis()
        caps = json.loads((self.fake / "caps.json").read_text())
        caps["providers"][1]["models"].pop()
        (self.fake / "caps.json").write_text(json.dumps(caps))
        prior = "Intro\n<!-- converge-pr:review:start -->\nPrevious report\n<!-- converge-pr:review:end -->\n"
        (self.fake / "body.md").write_text(prior)
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("codex is not installed", json.loads(r.stdout)["handBack"])
        self.assertEqual((self.fake / "body.md").read_text(), prior)
        self.assertEqual(self.t3_calls(), [])

    def test_sol_only_deep_preflight(self) -> None:
        args = self.prepare_workflow()
        self.without_clis()
        caps = json.loads((self.fake / "caps.json").read_text())
        caps["providers"] = [caps["providers"][1]]
        caps["providers"][0]["models"].pop(0)
        (self.fake / "caps.json").write_text(json.dumps(caps))
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(json.loads(r.stdout)["roundsUsed"], 0)
        self.assertIn("codex is not installed", json.loads(r.stdout)["handBack"])
        self.assertEqual(self.t3_calls(), [])
        self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")

    def test_missing_astra_uses_t3_opus_and_standalone_fallback_uses_codex_judge(self) -> None:
        # 1) When T3 has claudeAgent Opus (even without Astra in T3), deep review routes through T3 Opus (no CLI needed).
        args = self.prepare_workflow()
        self.without_clis()
        caps = json.loads((self.fake / "caps.json").read_text())
        caps["providers"][1]["models"].pop(0)  # remove Astra from codexProxy, keep Sol + claudeProxy Opus
        (self.fake / "caps.json").write_text(json.dumps(caps))
        (self.fake / "answer-deep.json").write_text(json.dumps({"head": "HEAD_SHA", "findings": []}))
        r1 = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
        self.assertFalse((self.fake / "cli-called").exists())
        self.assertEqual({(c["target"]["providerInstanceId"], c["target"]["model"]) for c in self.t3_calls()}, {
            ("codexProxy", PRIMARY["id"]),
            ("claudeProxy", RISKY["id"]),
        })
        # 2) When T3 lacks BOTH claudeAgent Opus AND codex Astra, standalone codex exec runs HOST_JUDGE (never Claude ID).
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        caps["providers"] = [caps["providers"][1]]  # Sol only, no claudeProxy
        (self.fake / "caps.json").write_text(json.dumps(caps))
        (self.bin / "codex").write_text("""#!/bin/sh
echo "$*" > "$FAKE/cli-called"
while [ "$1" != -o ]; do shift; done
printf '{"head":"%s","findings":[]}\n' "$(git -C "$PWD" rev-parse HEAD)" > "$2"
""")
        (self.bin / "codex").chmod(0o755)
        r2 = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "done": "outcome two"}), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [PRIMARY["id"]])
        self.assertIn(f"-m {HOST_JUDGE['id']}", (self.fake / "cli-called").read_text())

    def test_sigterm_during_primary_review(self) -> None:
        # Exercise only the primary here. The parallel cancellation test expects both tasks.
        args = {**self.prepare_workflow(), "deep": False}
        (self.fake / "hang").touch()
        try:
            self.interrupt_workflow(args)
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not self.t3_cancels():
                time.sleep(0.05)
            self.assertEqual(self.t3_cancels(), [{"taskId": "task-1", "reason": "interrupted by SIGTERM"}])
        finally:
            (self.fake / "hang").unlink(missing_ok=True)

    def test_sigterm_during_fixer_startup(self) -> None:
        args = self.require_fix()
        (self.fake / "slow-start").touch()
        self.interrupt_workflow(args, group=True)
        self.assertEqual(self.t3_calls()[-1]["title"], "converge-pr: fixer r1")
        self.assertEqual(self.t3_cancels(), [{"taskId": "task-3", "reason": "interrupted by SIGTERM"}])

    def test_converge_pr_routes_agent_steps_through_t3_and_cancels_on_sigterm(self) -> None:
        args = self.prepare_workflow()
        caps = json.loads((self.fake / "caps.json").read_text())
        caps["providers"][1]["models"].pop()
        (self.fake / "caps.json").write_text(json.dumps(caps))
        (self.fake / "hang").write_text("1")
        # Only Sol needs the standalone CLI. Interrupt the delegated Astra review.
        (self.bin / "codex").write_text("""#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -o) o="$2"; shift ;; -C) c="$2"; shift ;; esac; shift; done
h="$(git -C "$c" rev-parse HEAD)"
sed "s/HEAD_SHA/$h/" "$FAKE/answer.json" > "$o"
""")
        (self.bin / "codex").chmod(0o755)
        self.interrupt_workflow(args)
        calls = self.t3_calls()
        self.assertEqual(calls[0]["target"]["providerInstanceId"], "claudeProxy")
        self.assertEqual(calls[0]["target"]["model"], RISKY["id"])
        cancels = self.t3_cancels()
        self.assertTrue(any(c["taskId"] == "task-1" for c in cancels), cancels)

    def wait_for_review_workers(self, review_kind: str) -> None:
        # A detached reviewer can still move or remove its checkout after the caller returns.
        deadline = time.monotonic() + 10
        for pid in (self.wt / ".git" / review_kind).glob("*/pid"):
            marker = pid.with_name("exit")
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker.exists(), f"review did not finish before teardown: {pid.parent}")

    def interrupt_workflow(self, args: dict, group: bool = False) -> None:
        self.addCleanup(self.wait_for_review_workers, "codex-review")
        proc = subprocess.Popen(
            ["node", str(CONVERGE_PR)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=self.wt, env=self.env, text=True, start_new_session=True,
        )
        try:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(args))
            proc.stdin.close()
            proc.stdin = None
            deadline = time.time() + 15
            while time.time() < deadline and not (self.fake / "t3-started").exists():
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            if not (self.fake / "t3-started").exists():
                proc.kill()
                out, err = proc.communicate(timeout=5)
                self.fail(f"workflow task did not start via T3\nstdout={out}\nstderr={err}")
            if group:
                os.killpg(proc.pid, signal.SIGTERM)
            else:
                proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 143)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)

    def test_converge_pr_completes_end_to_end_via_t3_proxies(self) -> None:
        args = self.prepare_workflow()
        pr_head = self.git("rev-parse", "HEAD")
        self.without_clis()
        (self.fake / "limit-once").touch()
        (self.fake / f"limit-{RISKY['id']}").write_text("HTTP 429 rate limit exceeded, retry-after 1s")
        (self.fake / "answer-deep.json").write_text(json.dumps({"head": "HEAD_SHA", "findings": []}))
        r = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((self.fake / "cli-called").exists())
        out = json.loads(r.stdout)
        self.assertTrue(out["ready"])
        self.assertEqual(out["reviewedHead"], pr_head)
        calls = self.t3_calls()
        self.assertEqual(sorted(c["target"]["model"] for c in calls), sorted([PRIMARY["id"], RISKY["id"], RISKY["id"]]))
        self.assertIn("retrying once in 1s", r.stderr)
        self.assertEqual({(c["target"]["providerInstanceId"], c["target"]["model"]) for c in calls}, {
            ("codexProxy", PRIMARY["id"]),
            ("claudeProxy", RISKY["id"]),
        })
        self.assertIn(f"Clean head: {pr_head} from {self.base}", (self.fake / "body.md").read_text())

    def test_opus_first_converge_records_astra_after_claude_usage_limit(self) -> None:
        args = {**self.prepare_workflow(), "deep": False, "opusFirst": True}
        (self.fake / f"limit-{RISKY['id']}").write_text("You've hit your limit · resets 7pm (UTC)")
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt,
                           env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        result = json.loads(r.stdout)
        models = [c["target"]["model"] for c in self.t3_calls()]
        self.assertEqual(models, [PRIMARY["id"], RISKY["id"], LAST["id"]])
        self.assertEqual(result["roundsUsed"], 1)
        self.assertIn(f"Extra review: Codex ({LAST['id']}, {LAST['effort']}, Opus was over its usage limit)", result["handoff"])
        self.assertIn(f"{LAST['id']}, {LAST['effort']}, Opus was over its usage limit", (self.fake / "body.md").read_text())

    def test_models_lock_converge_runs_every_step_on_single_model(self) -> None:
        args = {**self.require_fix(), "models": ["opus"], "deep": True}
        self.without_clis()
        self.env["AGENT_WORKFLOWS_ALLOWED_MODELS"] = "opus"
        answer = json.loads((self.fake / "answer.json").read_text())
        answer["findings"].append({**answer["findings"][0], "line": 2, "title": "false alarm"})
        (self.fake / "answer.json").write_text(json.dumps(answer))
        (self.fake / "answer-deep.json").write_text(json.dumps({"head": "HEAD_SHA", "findings": []}))
        (self.fake / "fix").touch()
        # The two reviews take task-1 and task-2; pre-fix judge takes task-3.
        (self.fake / "answer-task-4.json").write_text(json.dumps({"outcome": "done", "reason": "", "head": "HEAD_SHA", "dispositions": [
            {"id": "C1.1", "action": "fixed", "correctness": True, "test": "true", "reason": "fixed", "causedBy": ""},
            {"id": "C1.2", "action": "rejected", "correctness": False, "test": "", "reason": "not real", "causedBy": ""}]}))
        # Closure and arbiter start together in either order, so one answer serves both.
        for task in (5, 6):
            (self.fake / f"answer-task-{task}.json").write_text(json.dumps({
                "head": "HEAD_SHA", "preserved": True, "evidence": ["checked"], "results": [{"id": "C1.1", "closed": True, "reason": "ok"}],
                "verdict": "rejection-valid", "reason": "ok"}))
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        titles = {c["title"].removeprefix("converge-pr: ") for c in self.t3_calls()}
        self.assertLessEqual({"deep review r1", "fixer r1", "closure r1", "arbiter C1.2"}, titles)
        self.assertEqual({c["target"]["model"] for c in self.t3_calls()}, {RISKY["id"]})
        self.assertIn("the extra review is a second run of the same model", (self.fake / "body.md").read_text())

    def test_models_lock_converge_stops_on_a_usage_limit(self) -> None:
        args = {**self.prepare_workflow(), "models": ["opus"], "deep": False}
        (self.fake / f"limit-{RISKY['id']}").write_text("You've hit your limit · resets 7pm (UTC)")
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertFalse(json.loads(r.stdout)["ready"])
        self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [RISKY["id"]])
        self.assertFalse((self.fake / "cli-called").exists())

    def test_models_lock_converge_retries_other_failures_once(self) -> None:
        args = {**self.prepare_workflow(), "models": ["opus"], "deep": False}
        (self.fake / f"limit-{RISKY['id']}").write_text("internal server error")
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [RISKY["id"]] * 2)

    def test_allowed_models_stop_the_converge_fallback_to_astra_and_block_widening(self) -> None:
        args = self.prepare_workflow()
        self.env["AGENT_WORKFLOWS_ALLOWED_MODELS"] = "sol,opus"
        (self.fake / f"limit-{RISKY['id']}").write_text("You've hit your limit · resets 7pm (UTC)")
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual({c["target"]["model"] for c in self.t3_calls()}, {PRIMARY["id"], RISKY["id"]})
        self.assertFalse((self.fake / "cli-called").exists())
        # Workflow models arg cannot widen a stricter AGENT_WORKFLOWS_ALLOWED_MODELS session lock.
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        self.env["AGENT_WORKFLOWS_ALLOWED_MODELS"] = "opus"
        r_widen = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "models": ["sol"]}), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r_widen.returncode, 2, r_widen.stderr + r_widen.stdout)
        self.assertIn("no allowed models remain", r_widen.stderr)
        self.assertEqual(self.t3_calls(), [])

        # Disallowed executedModel reported at completion must be rejected and never accepted as ready.
        (self.fake / f"limit-{RISKY['id']}").unlink(missing_ok=True)
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        (self.fake / "executed-model-all").write_text(PRIMARY["id"])
        r_sub = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "models": ["opus"], "deep": False, "done": "exec guard"}), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
        (self.fake / "executed-model-all").unlink(missing_ok=True)
        self.assertEqual(r_sub.returncode, 1, r_sub.stderr + r_sub.stdout)
        self.assertFalse(json.loads(r_sub.stdout)["ready"])

        # With models=["opus","astra"] and deep=True OR opusFirst=True, primary uses Opus and extra review uses distinct Astra.
        for extra_flag in ({"deep": True}, {"opusFirst": True}):
            with self.subTest(extra_flag=extra_flag):
                (self.fake / "body.md").write_text("Intro\n")
                (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
                (self.fake / "seq").unlink(missing_ok=True)
                self.env.pop("AGENT_WORKFLOWS_ALLOWED_MODELS", None)
                (self.fake / "answer-deep.json").write_text(json.dumps({"head": "HEAD_SHA", "findings": []}))
                r_dist = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "models": ["opus", "astra"], **extra_flag, "done": f"distinct pair {extra_flag}"}), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
                self.assertEqual(r_dist.returncode, 0, r_dist.stderr + r_dist.stdout)
                self.assertTrue(json.loads(r_dist.stdout)["ready"])
                self.assertEqual({c["target"]["model"] for c in self.t3_calls()}, {RISKY["id"], LAST["id"]})

        # Under sol,opus lock, an allowed executedModel substitution reports the executed model in reviewer too.
        (self.fake / "executed-model-all").write_text(RISKY["id"])
        r_attr = subprocess.run(["node", str(CODEX_REVIEW), "main", "--models", "sol,opus", "--done", "attr check"], cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=30)
        (self.fake / "executed-model-all").unlink(missing_ok=True)
        self.assertEqual(r_attr.returncode, 0, r_attr.stderr + r_attr.stdout)
        attr_out = json.loads(r_attr.stdout)
        self.assertEqual(attr_out["model"], RISKY["id"])
        self.assertIn(RISKY["label"], attr_out["reviewer"])

        # With sol,opus allowed, if Sol hits usage limit and Opus fails with server error, converge must not retry Sol again.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        (self.fake / f"limit-{PRIMARY['id']}").write_text("You've hit your usage limit.")
        (self.fake / f"limit-{RISKY['id']}").write_text("internal server error")
        r_no_retry = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "models": ["sol", "opus"], "deep": False, "done": "no retry after limit"}), cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=60)
        (self.fake / f"limit-{PRIMARY['id']}").unlink(missing_ok=True)
        (self.fake / f"limit-{RISKY['id']}").unlink(missing_ok=True)
        self.assertEqual(r_no_retry.returncode, 1, r_no_retry.stderr + r_no_retry.stdout)
        self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [PRIMARY["id"], RISKY["id"]])

    def test_opus_first_converge_hands_back_on_other_claude_failure(self) -> None:
        args = {**self.prepare_workflow(), "opusFirst": True}
        (self.fake / f"limit-{RISKY['id']}").write_text("API Error: 429 Too Many Requests")
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt,
                           env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        result = json.loads(r.stdout)
        self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [PRIMARY["id"], RISKY["id"]])
        self.assertTrue(result["resume"])
        self.assertIn("Clean head: none yet", (self.fake / "body.md").read_text())

    def test_extra_review_hands_back_when_primary_already_fell_back_to_astra(self) -> None:
        args = {**self.prepare_workflow(), "deep": True, "opusFirst": True}
        (self.fake / f"limit-{PRIMARY['id']}").write_text("You've hit your usage limit.")
        (self.fake / f"limit-{CLAUDE['id']}").write_text("You've hit your limit · resets 7pm (UTC)")
        answer = json.loads((self.fake / "answer.json").read_text())
        answer["findings"] = [{"severity": "P3", "correctness": False, "file": "a.go", "line": 2, "title": "minor nit", "scenario": "s"}]
        (self.fake / "answer.json").write_text(json.dumps(answer))
        r = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt,
                           env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        result = json.loads(r.stdout)
        self.assertFalse(result["ready"])
        self.assertEqual([c["target"]["model"] for c in self.t3_calls()], [PRIMARY["id"], CLAUDE["id"], LAST["id"]])
        self.assertIn("distinct second model", result["handBack"])
        self.assertIn("Sol and Opus were over their usage limits", result["handoff"])
        body = (self.fake / "body.md").read_text()
        self.assertIn("Clean head: none yet", body)
        self.assertIn("minor nit", body)

    def test_codex_review_worker_cancels_t3_task_on_sigterm(self) -> None:
        (self.fake / "hang").write_text("1")
        common = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        review_dir = common / "codex-review" / f"{self.head[:12]}-{self.base[:12]}"
        review_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            ["node", str(CODEX_REVIEW), self.base, "--now", self.head],
            cwd=self.wt, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.time() + 15
            while time.time() < deadline and not (self.fake / "t3-started").exists():
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertTrue((self.fake / "t3-started").exists(), "review worker did not start T3 task")
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 143)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
        cancels = self.t3_cancels()
        self.assertTrue(any(c["taskId"] == "task-1" for c in cancels), cancels)

    def test_worktree_isolation_falls_back_in_non_git_parent_workspace(self) -> None:
        (self.fake / "reject-worktree").write_text("1")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.t3_calls()
        self.assertEqual([c.get("isolation") for c in calls], ["worktree", None])
        log = next((self.wt / ".git" / "codex-review").glob("*/codex.log")).read_text()
        self.assertIn("isolation=shared-fallback", log)
        worker_log = next((self.wt / ".git" / "codex-review").glob("*/log")).read_text()
        self.assertIn("worktree isolation unavailable", worker_log)

    def test_unfenced_final_null_does_not_reuse_fenced_draft(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
const clean = JSON.stringify({{ head: 'a', risky: false, risk: 'none', evidence: ['ok'], findings: [] }})
const v1 = t3.extractJson('Draft:\\n```json\\n' + clean + '\\n```\\nnull')
const v2 = t3.extractJson('Draft:\\n```json\\n' + clean + '\\n```\\nUpdated:\\nnull')
const v3 = t3.extractJson('Final:\\n```json\\n' + clean + '\\n```\\nDone.')
console.log(JSON.stringify({{ v1, v2, v3 }}))
"""
        r = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        out = json.loads(r.stdout)
        self.assertIsNone(out["v1"])
        self.assertIsNone(out["v2"])
        self.assertIsNotNone(out["v3"])

    def test_retry_after_late_launch_timeout_runs_fresh_attempt(self) -> None:
        (self.fake / "slow-review").write_text("1.5")
        (self.fake / f"answer-{RISKY['id']}.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Keep it small."}))
        r1 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r1.returncode, 3)
        self.assertIn("timed out after 1s", r1.stderr)
        (self.fake / "slow-review").unlink()
        r2 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(json.loads(r2.stdout)["approach"], "Keep it small.")

    def test_sigterm_keeps_unmatched_standalone_reviewer_detached(self) -> None:
        no_codex = {"providers": [p for p in DEFAULT_CAPS["providers"] if p["driverKind"] != "codex"]}
        (self.fake / "caps.json").write_text(json.dumps(no_codex))
        (self.bin / "codex").write_text("""#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -o) o="$2"; shift ;; -C) c="$2"; shift ;; esac; shift; done
touch "$FAKE/cli-started"
sleep 1.5
h="$(git -C "$c" rev-parse HEAD)"
sed "s/HEAD_SHA/$h/" "$FAKE/answer.json" > "$o"
""")
        (self.bin / "codex").chmod(0o755)
        proc = subprocess.Popen(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one"],
            cwd=self.wt, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.time() + 10
            while time.time() < deadline and not (self.fake / "cli-started").exists():
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertTrue((self.fake / "cli-started").exists(), "standalone reviewer did not start")
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 143)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
        # The detached worker still moves its checkout after the CLI returns.
        review = next((self.wt / ".git" / "codex-review").glob("*/pid")).parent
        deadline = time.time() + 10
        while time.time() < deadline and not (review / "exit").exists():
            time.sleep(0.05)
        self.assertEqual((review / "exit").read_text().strip(), "0", (review / "log").read_text())
        self.assertEqual(json.loads((review / "out").read_text())["head"], self.head)

    def test_is_task_done_waits_for_pending_children_even_when_result_available(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
console.log(JSON.stringify({{
  pendingWithResult: t3.isTaskDone({{ status: 'completed', workState: 'result_available', hasPendingChildRuns: true }}),
  waitingForChildren: t3.isTaskDone({{ status: 'completed', workState: 'waiting_for_children', hasPendingChildRuns: false }}),
  workingCompleted: t3.isTaskDone({{ status: 'completed', workState: 'working', hasPendingChildRuns: false }}),
  doneResult: t3.isTaskDone({{ status: 'completed', workState: 'result_available', hasPendingChildRuns: false }}),
}}))
"""
        out = json.loads(subprocess.check_output(["node", "-e", script], text=True))
        self.assertFalse(out["pendingWithResult"])
        self.assertFalse(out["waitingForChildren"])
        self.assertFalse(out["workingCompleted"])
        self.assertTrue(out["doneResult"])
        (self.fake / "pending-children-once").touch()
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreaterEqual(int((self.fake / "task-1.polls").read_text()), 3)

    def test_read_only_isolation_fails_closed_on_worktree_errors_and_by_default(self) -> None:
        # Even with allowSharedFallback (codex-review), an arbitrary worktree error must not retry in shared mode.
        (self.fake / "reject-worktree").write_text("worktree creation failed: disk full")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 3)
        self.assertEqual([c.get("isolation") for c in self.t3_calls()], ["worktree"])
        # Default runTaskAsync (allowSharedFallback=false, used by converge-pr) never falls back to shared checkout.
        (self.fake / "t3-calls.jsonl").unlink()
        (self.fake / "reject-worktree").write_text("isolation: worktree requires a git repository")
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
t3.runTaskAsync({{
  target: {{ providerInstanceId: 'codexProxy', model: {json.dumps(PRIMARY['id'])}, options: {{}} }},
  prompt: 'review', schema: {{ type: 'object', properties: {{}} }}, cwd: {json.dumps(str(self.wt))}, readOnly: true,
}}).then((res) => console.log(JSON.stringify(res)))
"""
        out = json.loads(subprocess.check_output(["node", "-e", script], env=self.env, text=True))
        self.assertFalse(out["ok"])
        self.assertEqual([c.get("isolation") for c in self.t3_calls()], ["worktree"])

    def test_polling_does_not_accelerate_near_timeout(self) -> None:
        (self.fake / "hang").touch()
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
t3.runTaskAsync({{
  target: {{ providerInstanceId: 'codexProxy', model: {json.dumps(PRIMARY['id'])}, options: {{}} }},
  prompt: 'review', schema: {{ type: 'object', properties: {{}} }}, cwd: {json.dumps(str(self.wt))},
  readOnly: false, timeoutMs: 1100, pollMs: 400,
}}).then((res) => console.log(JSON.stringify(res)))
"""
        out = json.loads(subprocess.check_output(["node", "-e", script], env=self.env, text=True))
        self.assertTrue(out["timedOut"])
        self.assertTrue(out["settled"])
        polls = int((self.fake / "task-1.polls").read_text())
        self.assertLessEqual(polls, 4, f"polling accelerated near timeout: {polls} polls in 1.1s")

    def test_timeout_retry_blocks_overlap_while_previous_worker_is_still_settling(self) -> None:
        # Worker 1 times out at 1s while its late delegate_task launcher takes 7s; a fast retry with --wait 1 must
        # refuse to overlap instead of spawning a second worker in the same directory.
        (self.fake / "slow-review").write_text("7")
        (self.fake / f"answer-{RISKY['id']}.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Keep it small."}))
        r1 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--wait", "4", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r1.returncode, 3, r1.stderr)
        r2 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--wait", "1", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2.returncode, 2, r2.stderr)
        self.assertIn("still settling", r2.stderr)
        # Once worker 1 settles its late cancellation, a retry runs cleanly.
        (self.fake / "slow-review").unlink()
        r3 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "5", "--wait", "15", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(json.loads(r3.stdout)["approach"], "Keep it small.")
        self.assertTrue(any(c["taskId"] == "task-1" for c in self.t3_cancels()))

    def test_unconfirmed_cancellation_blocks_retry_until_task_settles_and_awaits_cancel(self) -> None:
        # 1) Direct runTaskAsync: cancel() awaits verification and returns settled=False when task stays active.
        (self.fake / "hang").touch()
        (self.fake / "fail-cancel").touch()
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
let stop
t3.runTaskAsync({{
  target: {{ providerInstanceId: 'codexProxy', model: {json.dumps(PRIMARY['id'])}, options: {{}} }},
  prompt: 'review', schema: {{ type: 'object', properties: {{}} }}, cwd: {json.dumps(str(self.wt))},
  readOnly: false, timeoutMs: 10000, pollMs: 100,
  onCancelRegister: (fn) => {{ stop = fn; return () => {{}} }},
}}).then((res) => console.log(JSON.stringify(res)))
setTimeout(() => stop('SIGTERM'), 250)
"""
        out = json.loads(subprocess.check_output(["node", "-e", script], env=self.env, text=True))
        self.assertEqual(out["status"], "cancelled")
        self.assertFalse(out["settled"])
        # 2) codex-review: when timeout cancellation fails and task remains active, retry is refused until settled.
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "t3-cancels.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        (self.fake / f"answer-{RISKY['id']}.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Keep it small."}))
        r1 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--wait", "5", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r1.returncode, 3, r1.stderr)
        r2 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "5", "--wait", "5", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2.returncode, 2, r2.stderr)
        self.assertIn("unconfirmed cancellation", r2.stderr)
        # Once the stuck task completes/settles, the retry clears the unsettled marker and succeeds.
        (self.fake / "hang").unlink()
        (self.fake / "fail-cancel").unlink()
        r3 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "5", "--wait", "10", "--done", "brief"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(json.loads(r3.stdout)["approach"], "Keep it small.")
        # 3) SIGTERM on a worker whose cancellation fails must preserve its checkout and persist unsettled marker.
        (self.fake / "hang").touch()
        (self.fake / "fail-cancel").touch()
        (self.fake / "t3-started").unlink(missing_ok=True)
        common = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        review_dir = common / "codex-review" / f"{self.head[:12]}-{self.base[:12]}"
        review_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            ["node", str(CODEX_REVIEW), self.base, "--now", self.head],
            cwd=self.wt, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.time() + 15
            while time.time() < deadline and not (self.fake / "t3-started").exists():
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertTrue((self.fake / "t3-started").exists())
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 143)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
        self.assertTrue((review_dir / "tree").exists(), "unsettled worker deleted active checkout on SIGTERM")
        self.assertTrue((review_dir / "unsettled").exists(), "unsettled worker did not persist unsettled marker on SIGTERM")
        (self.fake / "hang").unlink()
        (self.fake / "fail-cancel").unlink()
        r4 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "outcome one"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r4.returncode, 0, r4.stderr)
        # 4) SIGTERM arriving AFTER launch timeout while late launcher is still alive must wait for late cancellation.
        (self.fake / "t3-cancels.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        (self.fake / "slow-review").write_text("2.5")
        (self.fake / "fail-cancel").touch()
        (self.fake / "hang").touch()
        (self.fake / f"answer-{RISKY['id']}.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Keep it small."}))
        app_dir = common / "approach-review" / f"{self.head[:12]}-{self.base[:12]}-{__import__('hashlib').sha256(json.dumps([['late-sig'], []], separators=(',', ':')).encode()).hexdigest()[:12]}"
        app_dir.mkdir(parents=True, exist_ok=True)
        proc2 = subprocess.Popen(
            ["node", str(CODEX_REVIEW), self.base, "--now", self.head, "--approach", "--approach-timeout", "1", "--done", "late-sig"],
            cwd=self.wt, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.time() + 10
            while time.time() < deadline and not (app_dir / "timed_out").exists():
                if proc2.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertTrue((app_dir / "timed_out").exists(), "worker did not hit launch timeout")
            proc2.send_signal(signal.SIGTERM)
            proc2.communicate(timeout=10)
            self.assertEqual(proc2.returncode, 143)
        finally:
            if proc2.poll() is None:
                proc2.kill()
                proc2.communicate(timeout=5)
            (self.fake / "slow-review").unlink(missing_ok=True)
            (self.fake / "fail-cancel").unlink(missing_ok=True)
            (self.fake / "hang").unlink(missing_ok=True)
        self.assertTrue(any(c["taskId"] == "task-1" for c in self.t3_cancels()), self.t3_cancels())
        self.assertTrue((app_dir / "unsettled").exists(), "post-timeout SIGTERM lost unsettled marker")
        self.assertTrue((app_dir / "tree").exists(), "post-timeout SIGTERM deleted active checkout")

    def test_lost_launch_reply_ambiguous_cancel_and_unsettled_converge_retry(self) -> None:
        # 1) Ambiguous task_cancel reply (omitting cancelled: true) must verify status and return settled=False while active.
        (self.fake / "hang").touch()
        (self.fake / "ambiguous-cancel").touch()
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
t3.runTaskAsync({{
  target: {{ providerInstanceId: 'codexProxy', model: {json.dumps(PRIMARY['id'])}, options: {{}} }},
  prompt: 'review', schema: {{ type: 'object', properties: {{}} }}, cwd: {json.dumps(str(self.wt))},
  readOnly: false, timeoutMs: 300, pollMs: 100,
}}).then((res) => console.log(JSON.stringify(res)))
"""
        out = json.loads(subprocess.check_output(["node", "-e", script], env=self.env, text=True))
        self.assertFalse(out["settled"])
        (self.fake / "ambiguous-cancel").unlink()
        (self.fake / "hang").unlink()

        # 2) Lost late launcher reply (exits without taskId after timeout) must persist unsettled marker, keep tree, and block retry.
        (self.fake / "slow-review").write_text("1.8")
        (self.fake / "drop-launch-reply").touch()
        r1 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--wait", "5", "--done", "lost-reply"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r1.returncode, 3, r1.stderr)
        common = Path(subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=self.wt, text=True).strip())
        app_dir = common / "approach-review" / f"{self.head[:12]}-{self.base[:12]}-{__import__('hashlib').sha256(json.dumps([['lost-reply'], []], separators=(',', ':')).encode()).hexdigest()[:12]}"
        deadline = time.time() + 10
        while time.time() < deadline and not (app_dir / "exit").exists():
            time.sleep(0.05)
        self.assertTrue((app_dir / "unsettled").exists(), "lost launcher reply did not persist unsettled marker")
        self.assertEqual(json.loads((app_dir / "unsettled").read_text())["taskId"], "")
        self.assertTrue((app_dir / "tree").exists(), "lost launcher reply deleted active checkout")
        (self.fake / "slow-review").unlink()
        (self.fake / "drop-launch-reply").unlink()
        r2 = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "5", "--wait", "5", "--done", "lost-reply"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2.returncode, 2, r2.stderr)
        self.assertIn("unconfirmed cancellation", r2.stderr)

        # 2b) Lost launcher reply BEFORE timeout must also fail closed, persist unsettled, preserve tree, and block retry.
        (self.fake / "drop-launch-reply").touch()
        r2b = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "5", "--wait", "5", "--done", "pre-timeout-lost"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2b.returncode, 3, r2b.stderr)
        app_dir_pre = common / "approach-review" / f"{self.head[:12]}-{self.base[:12]}-{__import__('hashlib').sha256(json.dumps([['pre-timeout-lost'], []], separators=(',', ':')).encode()).hexdigest()[:12]}"
        self.assertTrue((app_dir_pre / "unsettled").exists(), "pre-timeout lost reply did not persist unsettled marker")
        self.assertTrue((app_dir_pre / "tree").exists(), "pre-timeout lost reply deleted active checkout")
        (self.fake / "drop-launch-reply").unlink()
        r2c = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "5", "--wait", "5", "--done", "pre-timeout-lost"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2c.returncode, 2, r2c.stderr)
        self.assertIn("unconfirmed cancellation", r2c.stderr)

        # 3) converge-pr must NOT retry a rate-limited task_status error OR resume while the unsettled fixer is still active.
        args = self.prepare_workflow()
        args.pop("deep", None)
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        (self.fake / "answer.json").write_text(json.dumps({
            "head": "HEAD_SHA", "risky": False, "risk": "none", "evidence": ["checked"],
            "findings": [{"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "bug", "scenario": "boom"}],
        }))
        (self.fake / "status-rate-limit-impl").touch()
        (self.fake / "fail-cancel").touch()
        r3 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps(args),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r3.returncode, 1, r3.stderr + r3.stdout)
        fixer_calls = [c for c in self.t3_calls() if c.get("title") == "converge-pr: fixer r1"]
        self.assertEqual(len(fixer_calls), 1, f"converge-pr retried unsettled fixer: {fixer_calls}")
        # Resume while the previous fixer is still unsettled must refuse immediately without launching another fixer.
        r4 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps(args),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r4.returncode, 2, r4.stderr + r4.stdout)
        self.assertIn("unconfirmed cancellation", r4.stderr)
        fixer_calls_after = [c for c in self.t3_calls() if c.get("title") == "converge-pr: fixer r1"]
        self.assertEqual(len(fixer_calls_after), 1, f"resume launched overlapping fixer: {fixer_calls_after}")
        # Once the stuck fixer settles without mutating HEAD, resuming clears converge-unsettled.json and completes cleanly.
        (self.fake / "status-rate-limit-impl").unlink()
        (self.fake / "fail-cancel").unlink()
        # task-1 review, task-2 judge r1, task-3 rate-limited fixer r1, task-4 resumed fixer r1, task-5 arbiter.
        (self.fake / "answer-task-4.json").write_text(json.dumps({
            "outcome": "done", "reason": "not a bug", "head": "HEAD_SHA",
            "dispositions": [{"id": "C1.1", "correctness": False, "action": "rejected", "reason": "false positive", "test": "", "causedBy": ""}],
        }))
        (self.fake / "answer-task-5.json").write_text(json.dumps({
            "verdict": "rejection-valid", "reason": "confirmed",
        }))
        r5 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps(args),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r5.returncode, 0, r5.stderr + r5.stdout)
        self.assertTrue(json.loads(r5.stdout)["ready"])

    def test_concurrent_unsettled_tasks_and_unconfirmed_rejection_fail_closed(self) -> None:
        # 1) Non-git wording on stderr from a crashed launcher (no MCP isError) must NOT trigger shared fallback.
        (self.fake / "drop-launch-reply").write_text("not a git repository")
        r = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--done", "crash-stderr"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 3)
        self.assertEqual([c.get("isolation") for c in self.t3_calls()], ["worktree"])

        # 2) cancel() during a pre-timeout lost launch reply must resolve False (unsettled), not True.
        (self.fake / "slow-review").write_text("0.4")
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
let stop
const p = t3.runTaskAsync({{
  target: {{ providerInstanceId: 'codexProxy', model: {json.dumps(PRIMARY['id'])}, options: {{}} }},
  prompt: 'review', schema: {{ type: 'object', properties: {{}} }}, cwd: {json.dumps(str(self.wt))},
  readOnly: false, timeoutMs: 5000, pollMs: 100,
  onCancelRegister: (fn) => {{ stop = fn; return () => {{}} }},
}})
setTimeout(() => stop('SIGTERM').then((s) => console.log(JSON.stringify({{ cancelSettled: s }}))), 100)
p.then(() => {{}})
"""
        out = json.loads(subprocess.check_output(["node", "-e", script], env=self.env, text=True))
        self.assertFalse(out["cancelSettled"])
        (self.fake / "slow-review").unlink()
        (self.fake / "drop-launch-reply").unlink()

        # 3) Concurrent unsettled tasks in converge-unsettled/: settling only one removes only its file.
        args = self.prepare_workflow()
        git_dir = Path(subprocess.check_output(["git", "-C", str(self.wt), "rev-parse", "--absolute-git-dir"], text=True).strip())
        unsettled_dir = git_dir / "converge-unsettled"
        unsettled_dir.mkdir(parents=True, exist_ok=True)
        # Create two recorded tasks: task-1 (still hanging) and task-2 (done).
        for tid in ("task-1", "task-2"):
            (self.fake / f"{tid}.req.json").write_text(json.dumps({
                "title": "converge-pr: arbiter", "role": "review",
                "target": {"providerInstanceId": "codexProxy", "model": PRIMARY["id"]},
                "task": f"Work ONLY in {self.wt}. Use git.",
            }))
            (self.fake / f"{tid}.polls").write_text("2")
            (unsettled_dir / f"{tid}.json").write_text(json.dumps({"key": tid, "taskId": tid}))
        (self.fake / "hang").touch()
        r_block = subprocess.run(
            ["node", str(CONVERGE_PR)], input=json.dumps(args),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r_block.returncode, 2, r_block.stderr)
        self.assertIn("task-1", r_block.stderr)
        self.assertIn("task-2", r_block.stderr)
        # Keep task-1 active via polls=0 (<2) while task-2 completes (polls=2): task-2 file is removed, task-1 stays!
        (self.fake / "hang").unlink()
        (self.fake / "task-1.polls").write_text("0")
        r_partial = subprocess.run(
            ["node", str(CONVERGE_PR)], input=json.dumps(args),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r_partial.returncode, 2, r_partial.stderr)
        self.assertIn("task-1", r_partial.stderr)
        self.assertNotIn("task-2", r_partial.stderr)
        self.assertEqual(sorted(p.name for p in unsettled_dir.glob("*.json")), ["task-1.json"])

        # 4) Late explicit MCP rejection after launch timeout confirms non-acceptance (settled=True) and does not block retries.
        (unsettled_dir / "task-1.json").unlink(missing_ok=True)
        # 5) Launcher spawn error (ENOENT) must settle cleanly without firing onLateCancel(settled=False).
        bad_env = {**self.env, "T3_ACP_MCP_CALL": str(self.fake / "does-not-exist")}
        spawn_script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
let late = 0
t3.runTaskAsync({{
  target: {{ providerInstanceId: 'codexProxy', model: {json.dumps(PRIMARY['id'])}, options: {{}} }},
  prompt: 'review', schema: {{ type: 'object', properties: {{}} }}, cwd: {json.dumps(str(self.wt))},
  readOnly: false, timeoutMs: 2000, onLateCancel: () => {{ late++ }},
}}).then((res) => setTimeout(() => console.log(JSON.stringify({{ settled: res.settled, late }})), 100))
"""
        spawn_out = json.loads(subprocess.check_output(["node", "-e", spawn_script], env=bad_env, text=True))
        self.assertTrue(spawn_out["settled"])
        self.assertEqual(spawn_out["late"], 0)
        (self.fake / "slow-review").write_text("1.5")
        (self.fake / "reject-worktree").write_text("worktree creation failed: disk full")
        (self.fake / f"answer-{RISKY['id']}.json").write_text(json.dumps({"head": "HEAD_SHA", "approach": "Keep it small."}))
        r_late_rej = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "1", "--wait", "5", "--done", "late-reject"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r_late_rej.returncode, 3, r_late_rej.stderr)
        common = Path(subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=self.wt, text=True).strip())
        app_dir_rej = common / "approach-review" / f"{self.head[:12]}-{self.base[:12]}-{__import__('hashlib').sha256(json.dumps([['late-reject'], []], separators=(',', ':')).encode()).hexdigest()[:12]}"
        deadline = time.time() + 10
        while time.time() < deadline and not (app_dir_rej / "exit").exists():
            time.sleep(0.05)
        self.assertFalse((app_dir_rej / "unsettled").exists(), "late explicit MCP rejection should settle cleanly")
        (self.fake / "slow-review").unlink()
        (self.fake / "reject-worktree").unlink()
        r_late_retry = subprocess.run(
            ["node", str(CODEX_REVIEW), self.base, "--approach", "--approach-timeout", "5", "--wait", "10", "--done", "late-reject"],
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r_late_retry.returncode, 0, r_late_retry.stderr)
        self.assertEqual(json.loads(r_late_retry.stdout)["approach"], "Keep it small.")

    def test_parallel_r1_same_model_handback_and_dual_sigterm_cancel(self) -> None:
        # 1) Non-opusFirst deep review runs codex r1 and deep review r1 in parallel, and still hands back if primary falls back to Astra.
        args = {**self.prepare_workflow(), "deep": True}
        (self.fake / f"limit-{PRIMARY['id']}").write_text("You've hit your usage limit.")
        (self.fake / f"limit-{CLAUDE['id']}").write_text("You've hit your limit · resets 7pm (UTC)")
        (self.fake / "answer-deep.json").write_text(json.dumps({"head": "HEAD_SHA", "findings": []}))
        r = subprocess.run(
            ["node", str(CONVERGE_PR)], input=json.dumps(args),
            cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        out = json.loads(r.stdout)
        self.assertFalse(out["ready"])
        self.assertIn("distinct second model", out["handBack"])
        self.assertIn(HOST_JUDGE["id"], out["handBack"])
        # 2) SIGTERM during parallel codex r1 || deep review r1 cancels BOTH active T3 tasks.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / f"limit-{PRIMARY['id']}").unlink(missing_ok=True)
        (self.fake / f"limit-{CLAUDE['id']}").unlink(missing_ok=True)
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "t3-cancels.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        (self.fake / "hang").touch()
        proc = subprocess.Popen(
            ["node", str(CONVERGE_PR)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=self.wt, env=self.env, text=True,
        )
        try:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps({**args, "done": "outcome two"}))
            proc.stdin.close()
            proc.stdin = None
            deadline = time.time() + 15
            while time.time() < deadline and len(self.t3_calls()) < 2:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertEqual(len(self.t3_calls()), 2, f"both parallel reviews should launch concurrently: {self.t3_calls()}")
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
            (self.fake / "hang").unlink(missing_ok=True)
        # Poll briefly for detached codex-review worker cancellation to settle.
        cancel_deadline = time.time() + 4
        cancelled_ids = {c["taskId"] for c in self.t3_cancels()}
        while time.time() < cancel_deadline and len(cancelled_ids) < 2:
            time.sleep(0.05)
            cancelled_ids = {c["taskId"] for c in self.t3_cancels()}
        self.assertEqual(cancelled_ids, {"task-1", "task-2"}, f"expected both parallel tasks cancelled, got {cancelled_ids}")
        # 3) If T3 reports executedModel matching the primary model for deep review r1, distinctness fails closed.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "executed-model-deep").write_text(PRIMARY["id"])
        r_exec = subprocess.run(
            ["node", str(CONVERGE_PR)], input=json.dumps({**args, "done": "outcome three"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=30,
        )
        (self.fake / "executed-model-deep").unlink()
        self.assertEqual(r_exec.returncode, 1, r_exec.stderr + r_exec.stdout)
        self.assertIn("distinct second model", json.loads(r_exec.stdout)["handBack"])
        # 4) If T3 substitutes the same executedModel on BOTH primary and deep reviews, distinctness fails closed.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "executed-model-all").write_text("shared-substitute")
        r_sub = subprocess.run(
            ["node", str(CONVERGE_PR)], input=json.dumps({**args, "done": "outcome four"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=30,
        )
        (self.fake / "executed-model-all").unlink()
        self.assertEqual(r_sub.returncode, 1, r_sub.stderr + r_sub.stdout)
        self.assertIn("distinct second model", json.loads(r_sub.stdout)["handBack"])

    def test_b2_semantic_roles_fallback_closure_immutability_and_checkpoint_identity(self) -> None:
        # 1) Fixer runs Opus (execute, cross-family from primary Codex review), closure and arbiter run Opus (claudeProxy).
        args = self.require_fix()
        self.without_clis()
        answer = json.loads((self.fake / "answer.json").read_text())
        answer["findings"] = [
            {"severity": "P1", "correctness": True, "file": "b.go", "line": 1, "title": "real bug", "scenario": "s"},
            {"severity": "P1", "correctness": True, "file": "b.go", "line": 2, "title": "false alarm", "scenario": "s"},
        ]
        (self.fake / "answer.json").write_text(json.dumps(answer))
        (self.fake / "fix").touch()
        # task-1 is primary review, task-2 is judge r1.
        (self.fake / "answer-task-3.json").write_text(json.dumps({
            "outcome": "done", "reason": "settled", "head": "HEAD_SHA",
            "dispositions": [
                {"id": "C1.1", "action": "fixed", "correctness": True, "test": "true", "reason": "fixed", "causedBy": ""},
                {"id": "C1.2", "action": "rejected", "correctness": False, "test": "", "reason": "not real", "causedBy": ""},
            ],
        }))
        # Closure and arbitration start together, so either can be task 4.
        (self.fake / "answer-task-titles.json").write_text(json.dumps({
            "converge-pr: closure r1": {
                "head": "HEAD_SHA", "preserved": True, "evidence": ["checked"],
                "results": [{"id": "C1.1", "closed": True, "reason": "ok"}],
            },
            "converge-pr: arbiter C1.2": {"verdict": "rejection-valid", "reason": "ok"},
        }))
        r1 = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps(args), cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
        calls = self.t3_calls()
        self.assertCountEqual(
            [c["title"] for c in calls[3:]],
            ["converge-pr: closure r1", "converge-pr: arbiter C1.2"],
        )
        by_title = {c["title"]: (c["target"]["providerInstanceId"], c["target"]["model"], c["role"]) for c in calls}
        self.assertEqual(by_title["converge-pr: fixer r1"], ("claudeProxy", RISKY["id"], "implementation"))
        self.assertEqual(by_title["converge-pr: closure r1"], ("claudeProxy", RISKY["id"], "review"))
        self.assertEqual(by_title["converge-pr: arbiter C1.2"], ("claudeProxy", RISKY["id"], "review"))

        # 2) Strict Claude usage limit on deep review falls back to Astra (codexProxy); non-limit Claude error does NOT fall back.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        for p in self.fake.glob("answer-task-*.json"):
            p.unlink()
        (self.fake / "fix").unlink(missing_ok=True)
        answer["findings"] = []
        (self.fake / "answer.json").write_text(json.dumps(answer))
        (self.fake / "answer-deep.json").write_text(json.dumps({"head": "HEAD_SHA", "findings": []}))
        (self.fake / f"limit-{RISKY['id']}").write_text("You've hit your limit · resets 7pm (UTC)")
        r2 = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "deep": True, "done": "b2 fallback"}), cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        deep_models = [c["target"]["model"] for c in self.t3_calls() if c["title"] == "converge-pr: deep review r1"]
        self.assertEqual(deep_models, [RISKY["id"], HOST_JUDGE["id"]])
        self.assertIn(f"{HOST_JUDGE['id']} 0", (self.fake / "body.md").read_text())

        # Non-usage-limit Claude error must NOT fall back to Astra.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        (self.fake / f"limit-{RISKY['id']}").write_text("internal server error")
        r3 = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "deep": True, "done": "b2 no fallback"}), cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r3.returncode, 1, r3.stderr + r3.stdout)
        deep_models_err = [c["target"]["model"] for c in self.t3_calls() if c["title"] == "converge-pr: deep review r1"]
        self.assertEqual(deep_models_err, [RISKY["id"]])
        # 3) Checkpoint identity includes roleConfig: removing claudeProxy between interruption and resume invalidates checkpoint.
        self.assertTrue(json.loads(r3.stdout)["resume"])
        caps = json.loads((self.fake / "caps.json").read_text())
        caps["providers"] = [p for p in caps["providers"] if p["providerInstanceId"] != "claudeProxy"]
        (self.fake / "caps.json").write_text(json.dumps(caps))
        r3_resume = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "deep": True, "done": "b2 no fallback"}), cwd=self.wt, env=self.env, capture_output=True, text=True)
        self.assertEqual(r3_resume.returncode, 1, r3_resume.stderr + r3_resume.stdout)
        self.assertIn("same worktree, head, base", json.loads(r3_resume.stdout)["handBack"])
        (self.fake / f"limit-{RISKY['id']}").unlink(missing_ok=True)
        (self.fake / "caps.json").write_text(json.dumps(DEFAULT_CAPS))

        # 4) Closure mutating the worktree must be caught and rejected (verifyUntouched=true), even with status.showUntrackedFiles=no.
        self.git("config", "status.showUntrackedFiles", "no")
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        answer["findings"] = [{"severity": "P1", "correctness": True, "file": "b.go", "line": 1, "title": "bug", "scenario": "s"}]
        (self.fake / "answer.json").write_text(json.dumps(answer))
        (self.fake / "fix").touch()
        (self.fake / "mutate-wt-on-closure").touch()
        (self.fake / "answer-task-3.json").write_text(json.dumps({
            "outcome": "done", "reason": "fixed", "head": "HEAD_SHA",
            "dispositions": [{"id": "C1.1", "action": "fixed", "correctness": True, "test": "true", "reason": "fixed", "causedBy": ""}],
        }))
        (self.fake / "answer-task-4.json").write_text(json.dumps({
            "head": "HEAD_SHA", "preserved": True, "evidence": ["checked"],
            "results": [{"id": "C1.1", "closed": True, "reason": "ok"}],
        }))
        r4 = subprocess.run(["node", str(CONVERGE_PR)], input=json.dumps({**args, "deep": False, "done": "b2 closure immutable"}), cwd=self.wt, env=self.env, capture_output=True, text=True)
        (self.fake / "mutate-wt-on-closure").unlink(missing_ok=True)
        (self.wt / "stray-closure.txt").unlink(missing_ok=True)
        self.assertEqual(r4.returncode, 1, r4.stderr + r4.stdout)
        self.assertIn("worktree changed during isolated-worktree task", r4.stderr)

    def test_cancel_during_worktree_rejection_skips_shared_fallback(self) -> None:
        (self.fake / "reject-worktree").write_text("isolation: worktree requires a git repository")
        (self.fake / "slow-review").write_text("0.4")
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
;(async () => {{
  let cancelFn = null
  const p = t3.runTaskAsync({{
    target: {{ providerInstanceId: 'codexProxy', driverKind: 'codex', model: {json.dumps(PRIMARY["id"])} }},
    prompt: 'review', role: 'review', title: 'Review test', readOnly: true, allowSharedFallback: true,
    timeoutMs: 10000, onCancelRegister: (fn) => {{ cancelFn = fn; return () => {{}} }},
  }})
  setTimeout(() => cancelFn && cancelFn('interrupted'), 80)
  const r = await p
  console.log(JSON.stringify(r))
}})()
"""
        r = subprocess.run(["node", "-e", script], cwd=self.wt, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.t3_calls()
        self.assertEqual(len(calls), 1, f"cancelled launch must not trigger shared fallback: {calls}")
        self.assertEqual(calls[0].get("isolation"), "worktree")

    def test_resolve_profile_unit(self) -> None:
        script = f"""
const t3 = require({json.dumps(str(T3_MOD))})
console.log(JSON.stringify({{
  none: t3.resolveProfile(undefined, {{}}),
  emptyEnv: t3.resolveProfile(undefined, {{ AGENT_WORKFLOWS_PROFILE: '' }}),
  neonOpus: t3.resolveProfile('neon-opus', {{}}),
  fromEnv: t3.resolveProfile(undefined, {{ AGENT_WORKFLOWS_PROFILE: 'neon-opus' }}),
  overrideEnv: t3.resolveProfile('neon-lead', {{ AGENT_WORKFLOWS_PROFILE: 'neon-opus' }}),
  blankArg: t3.resolveProfile('', {{ AGENT_WORKFLOWS_PROFILE: 'neon-opus' }}),
  blankEnv: t3.resolveProfile(undefined, {{ AGENT_WORKFLOWS_PROFILE: '   ' }}),
  unknown: t3.resolveProfile('no-such-profile', {{}}),
  nonString: t3.resolveProfile(42, {{}}),
}}))
"""
        r = subprocess.run(["node", "-e", script], cwd=self.wt, env=self.env, capture_output=True, text=True, check=True)
        out = json.loads(r.stdout)
        self.assertFalse(out["none"]["active"])
        self.assertFalse(out["emptyEnv"]["active"])
        self.assertEqual(out["none"]["roles"]["execute"], "opus")
        self.assertTrue(out["neonOpus"]["active"])
        self.assertEqual(out["neonOpus"]["error"], "")
        self.assertEqual(out["neonOpus"]["roles"]["execute"], "opus")
        self.assertEqual(out["neonOpus"]["roles"]["reviewPrimary"], "opus")
        self.assertEqual(out["neonOpus"]["roles"]["reviewRisky"], "astra")
        self.assertEqual(out["neonOpus"]["roles"]["judge"], "astra")
        self.assertEqual(out["fromEnv"]["name"], "neon-opus")
        self.assertEqual(out["overrideEnv"]["name"], "neon-lead")
        self.assertEqual(out["overrideEnv"]["roles"]["execute"], "opus")
        for bad_key in ("blankArg", "blankEnv", "unknown", "nonString"):
            self.assertTrue(out[bad_key]["active"], bad_key)
            self.assertTrue(out[bad_key]["error"], bad_key)

    def test_neon_opus_profile_routing_dual_review_and_allowlist_precedence(self) -> None:
        args = self.require_fix()
        args.pop("deep", None)
        self.without_clis()
        # 1) profile: "neon-opus" with explicit deep: true runs parallel blind Opus + Astra reviews, judge, Opus fixer, Opus closure, Opus arbiter.
        answer = json.loads((self.fake / "answer.json").read_text())
        answer["findings"] = [
            {"severity": "P1", "correctness": True, "file": "b.go", "line": 1, "title": "real bug", "scenario": "s"},
            {"severity": "P1", "correctness": True, "file": "b.go", "line": 2, "title": "false alarm", "scenario": "s"},
        ]
        (self.fake / "answer.json").write_text(json.dumps(answer))
        (self.fake / "answer-deep.json").write_text(json.dumps({"head": "HEAD_SHA", "findings": []}))
        (self.fake / "fix").touch()
        (self.fake / "answer-task-4.json").write_text(json.dumps({
            "outcome": "done", "reason": "settled", "head": "HEAD_SHA",
            "dispositions": [
                {"id": "C1.1", "action": "fixed", "correctness": True, "test": "true", "reason": "fixed", "causedBy": ""},
                {"id": "C1.2", "action": "rejected", "correctness": False, "test": "", "reason": "not real", "causedBy": ""},
            ],
        }))
        # Closure and arbiter start together in either order, so one combined answer serves both.
        for task in (5, 6):
            (self.fake / f"answer-task-{task}.json").write_text(json.dumps({
                "head": "HEAD_SHA", "preserved": True, "evidence": ["checked"],
                "results": [{"id": "C1.1", "closed": True, "reason": "ok"}],
                "verdict": "rejection-valid", "reason": "ok",
            }))
        r1 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "deep": True, "done": "neon opus full"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
        calls1 = self.t3_calls()
        by_title1 = {c["title"]: (c["target"]["providerInstanceId"], c["target"]["model"], c["role"]) for c in calls1}
        primary_calls = [c for c in calls1 if c["title"].startswith("Review ")]
        self.assertEqual(len(primary_calls), 1, calls1)
        self.assertEqual(primary_calls[0]["target"]["model"], RISKY["id"])
        self.assertEqual(by_title1["converge-pr: deep review r1"], ("codexProxy", LAST["id"], "review"))
        self.assertEqual(by_title1["converge-pr: judge r1"], ("codexProxy", LAST["id"], "review"))
        self.assertEqual(by_title1["converge-pr: fixer r1"], ("claudeProxy", RISKY["id"], "implementation"))
        self.assertEqual(by_title1["converge-pr: closure r1"], ("codexProxy", LAST["id"], "review"))
        self.assertEqual(by_title1["converge-pr: arbiter C1.2"], ("codexProxy", LAST["id"], "review"))

        # 2) Explicit deep: false under neon-opus runs only primary Opus review (no deep review).
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        for p in self.fake.glob("answer-task-*.json"):
            p.unlink()
        (self.fake / "fix").unlink(missing_ok=True)
        answer["findings"] = []
        (self.fake / "answer.json").write_text(json.dumps(answer))
        r2 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "deep": False, "done": "neon opus single"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        calls2 = self.t3_calls()
        self.assertEqual(len(calls2), 1, calls2)
        self.assertEqual(calls2[0]["target"]["model"], RISKY["id"])

        # 3) AGENT_WORKFLOWS_PROFILE=neon-opus stays single-review by default; explicit deep: true runs dual review; args.profile="neon-lead" overrides it.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        r3 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "deep": True, "done": "neon opus env"}),
            cwd=self.wt, env={**self.env, "AGENT_WORKFLOWS_PROFILE": "neon-opus"}, capture_output=True, text=True,
        )
        self.assertEqual(r3.returncode, 0, r3.stderr + r3.stdout)
        models3 = {c["target"]["model"] for c in self.t3_calls()}
        self.assertEqual(models3, {RISKY["id"], LAST["id"]})

        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        r4 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-lead", "done": "override env profile"}),
            cwd=self.wt, env={**self.env, "AGENT_WORKFLOWS_PROFILE": "neon-opus"}, capture_output=True, text=True,
        )
        self.assertEqual(r4.returncode, 0, r4.stderr + r4.stdout)
        calls4 = self.t3_calls()
        self.assertEqual(len(calls4), 1, calls4)
        self.assertEqual(calls4[0]["target"]["model"], PRIMARY["id"])

        # 4) Allowlist precedence: AGENT_WORKFLOWS_ALLOWED_MODELS=sol,astra overrides neon-opus and never launches Opus.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        r5 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "deep": True, "done": "allowlist beats profile"}),
            cwd=self.wt, env={**self.env, "AGENT_WORKFLOWS_ALLOWED_MODELS": "sol,astra"}, capture_output=True, text=True,
        )
        self.assertEqual(r5.returncode, 0, r5.stderr + r5.stdout)
        models5 = [c["target"]["model"] for c in self.t3_calls()]
        self.assertEqual(set(models5), {PRIMARY["id"], LAST["id"]})
        self.assertNotIn(RISKY["id"], models5)

        # 5) neon-opus + opusFirst: true runs Opus primary and Astra second review without false collision.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        r6 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "opusFirst": True, "done": "neon opus first"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r6.returncode, 0, r6.stderr + r6.stdout)
        models6 = [c["target"]["model"] for c in self.t3_calls()]
        self.assertEqual(models6, [RISKY["id"], LAST["id"]])

        # 6) Unknown profile fails closed before any T3 call.
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        r7 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "unknown-profile", "done": "bad profile"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r7.returncode, 2, r7.stderr + r7.stdout)
        self.assertIn("unknown profile", r7.stderr)
        self.assertEqual(self.t3_calls(), [])

        # 7) Under neon-opus, execute runs Opus while judge/closure run Astra (cross-family from Opus primary); verify host-mode policy filtering.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        answer["findings"] = [
            {"severity": "P1", "correctness": True, "file": "b.go", "line": 1, "title": "bug", "scenario": "s"},
            {"severity": "P1", "correctness": True, "file": "b.go", "line": 2, "title": "compound fault", "scenario": "s", "faults": 2},
        ]
        (self.fake / "answer.json").write_text(json.dumps(answer))
        (self.fake / "fix").touch()
        # task-1 primary (Opus), task-2 judge (Astra, cross-family!), task-3 fixer (Opus), task-4 closure (Astra).
        (self.fake / "answer-task-2.json").write_text(json.dumps({
            "case_action": "proceed", "verdicts": [{"id": "C1.1", "verdict": "fix", "reason": "ok"}],
        }))
        (self.fake / "answer-task-3.json").write_text(json.dumps({
            "outcome": "done", "reason": "fixed", "head": "HEAD_SHA",
            "dispositions": [{"id": "C1.1", "action": "fixed", "correctness": True, "test": "true", "reason": "fixed", "causedBy": ""}],
        }))
        (self.fake / "answer-task-4.json").write_text(json.dumps({
            "head": "HEAD_SHA", "preserved": True, "evidence": ["checked"],
            "results": [{"id": "C1.1", "closed": True, "reason": "ok"}],
        }))
        r8 = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "deep": False, "done": "neon opus cross family"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r8.returncode, 0, r8.stderr + r8.stdout)
        out8 = json.loads(r8.stdout)
        self.assertTrue(out8["ready"], out8)
        # C1.2 (faults: 2) must be preserved through host.readJson and filtered out as follow-up before judge/fixer!
        self.assertTrue(any("C1.2" in f for f in out8["followUps"]), out8["followUps"])
        fixer_models = [c["target"]["model"] for c in self.t3_calls() if c["title"] == "converge-pr: fixer r1"]
        self.assertEqual(fixer_models, [RISKY["id"]])
        judge_models = [c["target"]["model"] for c in self.t3_calls() if c["title"] == "converge-pr: judge r1"]
        self.assertEqual(judge_models, [LAST["id"]])

        # 8) Checkpoint identity includes profile: resuming an interrupted neon-opus run without neon-opus fails closed.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        (self.fake / "seq").unlink(missing_ok=True)
        for p in self.fake.glob("answer-task-*.json"):
            p.unlink()
        (self.fake / "fix").unlink(missing_ok=True)
        answer["findings"] = []
        (self.fake / "answer.json").write_text(json.dumps(answer))
        (self.fake / f"limit-{LAST['id']}").write_text("internal server error")
        r_int = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "deep": True, "done": "neon opus checkpoint"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        (self.fake / f"limit-{LAST['id']}").unlink(missing_ok=True)
        self.assertEqual(r_int.returncode, 1, r_int.stderr + r_int.stdout)
        self.assertTrue(json.loads(r_int.stdout).get("resume"))
        r_mismatch = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-lead", "deep": True, "done": "neon opus checkpoint"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r_mismatch.returncode, 1, r_mismatch.stderr + r_mismatch.stdout)
        self.assertIn("same worktree, head, base", json.loads(r_mismatch.stdout)["handBack"])
        # Resuming with explicit profile="neon-opus" succeeds even if an overridden AGENT_WORKFLOWS_PROFILE differs across shells.
        r_override_int = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "deep": True, "done": "neon opus checkpoint"}),
            cwd=self.wt, env={**self.env, "AGENT_WORKFLOWS_PROFILE": "neon-lead"}, capture_output=True, text=True,
        )
        self.assertEqual(r_override_int.returncode, 0, r_override_int.stderr + r_override_int.stdout)
        self.assertTrue(json.loads(r_override_int.stdout)["ready"])

        # 9) Missing T3 Astra provider + missing codex CLI fails in preflight before spending a round even when T3 Opus is available.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        caps = json.loads((self.fake / "caps.json").read_text())
        caps["providers"] = [p for p in caps["providers"] if p["providerInstanceId"] != "codexProxy"]
        (self.fake / "caps.json").write_text(json.dumps(caps))
        try:
            r_no_astra = subprocess.run(
                ["node", str(CONVERGE_PR)],
                input=json.dumps({**args, "profile": "neon-opus", "deep": True, "done": "missing astra"}),
                cwd=self.wt, env=self.env, capture_output=True, text=True,
            )
        finally:
            (self.fake / "caps.json").write_text(json.dumps(DEFAULT_CAPS))
        self.assertEqual(r_no_astra.returncode, 1, r_no_astra.stderr + r_no_astra.stdout)
        res_no_astra = json.loads(r_no_astra.stdout)
        self.assertEqual(res_no_astra["roundsUsed"], 0)
        self.assertIn("codex is not installed", res_no_astra["handBack"])
        self.assertEqual(self.t3_calls(), [])

        # 10) Unavailable T3-only primary reviewer (e.g. neon with Sol-only T3) fails in preflight before launching any review.
        (self.fake / "body.md").write_text("Intro\n")
        (self.fake / "t3-calls.jsonl").unlink(missing_ok=True)
        r_no_neon = subprocess.run(
            ["node", str(CONVERGE_PR)],
            input=json.dumps({**args, "profile": "neon-opus", "models": ["neon", "sol"], "done": "missing neon"}),
            cwd=self.wt, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(r_no_neon.returncode, 1, r_no_neon.stderr + r_no_neon.stdout)
        res_no_neon = json.loads(r_no_neon.stdout)
        self.assertEqual(res_no_neon["roundsUsed"], 0)
        self.assertIn("requires T3 Code", res_no_neon["handBack"])
        self.assertEqual(self.t3_calls(), [])


if __name__ == "__main__":
    unittest.main()
