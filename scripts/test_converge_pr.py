"""Runs the converge-pr workflow with stub agents and a fake gh; real git, jq and bash."""

from __future__ import annotations

import base64
import http.server
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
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
let head, commits = 0
const setHead = (h) => fs.writeFileSync(path.join(S.fake, 'head'), head = h) // the PR head the fake gh reports
setHead('a'.repeat(40))
const calls = [], prompts = {}, agentTypes = {}
// With aliases, the step runs as in a user's interactive shell, where any short name may be an alias.
const shell = (cmd) => {
  const r = spawnSync(S.zsh ? 'zsh' : '/bin/bash', ['-c', S.aliases ? `shopt -s expand_aliases\n${S.aliases}\neval "$CMD"` : cmd],
    { encoding: 'utf8', timeout: 60000, env: { ...process.env, PATH: S.path, HOME: S.home, CMD: cmd } })
  return { exitCode: r.status, output: ((r.stdout || '') + (r.stderr || '')).slice(-6000) }
}
async function agent(prompt, { label, agentType, schema }) {
  calls.push(label)
  if (agentType) agentTypes[label] = agentType
  prompts[label] = prompt
  if ((S.moves || []).includes(label)) setHead('f'.repeat(40)) // HEAD advances under this step
  if ((S.nulls || []).includes(label)) return null // an agent that died
  const fx = (S.fixers || {})[label]
  if (label === 'bot fixer' && !schema.properties.dispositions.items.required.includes('correctness')) throw new Error('bot schema permits missing correctness')
  const rewritten = calls.includes('size rewrite') && /^((codex|deep review) r1)/.test(label)
  // Shell steps run for real; a Codex review answers through the fake reviewer script with this round's findings.
  if (/^(fetch base|read bots|read bot threads|reply to bot threads|write PR body|gate |codex r|read codex r)/.test(label)) {
    if (label === 'read bots') {
      const commit = (oid, nodes) => ({ commit: { oid, statusCheckRollup: { contexts: { nodes } } } })
      fs.writeFileSync(path.join(S.fake, 'threads.json'), JSON.stringify({ data: { node: { headRefOid: head,
        commits: { nodes: [commit('b'.repeat(40), S.older), commit(head, S.contexts)] }, reviewThreads: { nodes: S.threads } } } }))
    }
    const c = label.match(/^codex r(\d)/)
    if (c) {
      const findings = ((S.codex || {})[rewritten ? 'rewrite' : c[1]] || []).map((f) => ({ correctness: false, ...f })), risk = S.risk || { risky: true, reason: 'changes state' }
      fs.writeFileSync(path.join(S.fake, 'codex.json'), JSON.stringify((S.codexFail || []).includes(label) ? { exit: 3, err: 'no usable review: secret-dsn' }
        : { head, base: '', since: '', reviewer: S.reviewer || 'codex', risky: risk.risky, risk: risk.reason, counted: findings.filter((f) => f.correctness || f.severity !== 'P3').length, findings }))
    }
    const r = shell(prompt.split('\n').slice(2, -2).join('\n'))
    // The commit the fake PR is at, or the one a scenario says the gate saw before HEAD moved.
    if (/^(gate |codex r)/.test(label)) r.output = r.output.replace(/^GATED=\w+$/m, `GATED=${(S.gatedHead || {})[label] || head}`)
    // A model relaying the output may swap two opaque ids.
    if (S.garble && /^read bot/.test(label)) r.output = r.output.replace(/PRRT_[12]\b/g, (x) => x === 'PRRT_1' ? 'PRRT_2' : 'PRRT_1')
    return r
  }
  if (label === 'size check') return S.size
  if (/^deep review r(\d)/.test(label)) return { findings: ((S.deep || {})[rewritten ? 'rewrite' : label.slice(-1)] || []).map((f) => ({ correctness: false, ...f })) }
  if (fx) {
    if (fx.commit) setHead(String(++commits).repeat(40))
    if (fx.grow) shell(`cd ${JSON.stringify(S.args.wt)} && seq ${fx.grow} >> a.go && git -c user.name=t -c user.email=t@t commit -qam grow`) // real non-test lines
    return { outcome: fx.outcome || 'done', reason: fx.reason || '', head, dispositions: fx.dispositions || [] }
  }
  if (/^closure/.test(label)) return { results: [...new Set([...prompt.matchAll(/"id":"([^"]+)"/g)].map((m) => m[1]))].map((id) => ({ id, closed: true, reason: 'ok' })) }
  if (/^arbiter/.test(label)) return S.arbiter ?? { verdict: 'rejection-valid', reason: 'ok' }
  throw new Error(`unexpected agent ${label}`)
}
const parallel = (fns) => Promise.all(fns.map((f) => f()))
run(S.args, agent, parallel, () => {}, () => {})
  .then((result) => ({ result }), (e) => ({ error: String(e.message || e) }))
  .then((out) => console.log(JSON.stringify({ ...out, calls, prompts, agentTypes })))
"""

# Stands in for scripts/codex-review.js at its marketplace path: prints $FAKE/codex.json and logs its arguments.
REVIEWER = """const fs = require('fs'), f = (n) => process.env.FAKE + '/' + n
fs.appendFileSync(f('codex.log'), process.argv.slice(2).join(' ') + '\\n')
const v = JSON.parse(fs.readFileSync(f('codex.json'), 'utf8'))
if (v.exit) { console.error(v.err); process.exit(v.exit) }
console.log(JSON.stringify(v))
"""

# Query n serves $FAKE/q<n>.json when present (an empty one fails), else the pass's threads.json; later pages only when paginated.
# Body read n fails when $FAKE/view.fail holds n; an edit fails when $FAKE/edit.fail exists.
GH = """#!/bin/sh
case "$1 $2" in
  "pr view") case "$*" in
    *url*) cat "$FAKE/url" 2>/dev/null || echo https://github.com/o/r/pull/1 ;;
    *headRefOid*) cat "$FAKE/head" ;;
    *body*) n=$(( $(cat "$FAKE/views" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/views"
            [ "$n" != "$(cat "$FAKE/view.fail" 2>/dev/null)" ] || exit 1; cat "$FAKE/body.md" 2>/dev/null || : ;;
    *) echo PR_ID ;; esac ;;
  "pr edit") [ ! -f "$FAKE/edit.fail" ] || exit 1; cp "$5" "$FAKE/body.md"
             [ ! -f "$FAKE/edit.moves" ] || { rm "$FAKE/edit.moves"; echo eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee > "$FAKE/head"; } ;;
  "auth git-credential") cat > /dev/null; echo username=x-access-token; echo password=GHTOKEN ;;
  "api graphql") case "$*" in
    *mutation*) echo "$*" >> "$FAKE/mutations.log"; echo '{}' ;;
    *) n=$(( $(cat "$FAKE/n" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/n"
       q="$FAKE/q$n.json"; [ -f "$q" ] || q="$FAKE/threads.json"; [ -s "$q" ] || exit 1
       case "$*" in *--paginate*'$endCursor'*pageInfo*) cat "$q" ;; *) jq -c -n input "$q" ;; esac ;;
  esac ;;
esac
"""
SIZE = {"smallestLines": 100, "design": "", "elsewhere": False, "where": "", "elsewhereLines": 0, "cuts": []}
CODERABBIT = {"__typename": "StatusContext", "context": "CodeRabbit", "state": "SUCCESS",
              "description": "Review completed", "creator": {"login": "coderabbitai"}}


def thread(i: int, body: str, author: dict | None = None) -> dict:
    author = author or {"__typename": "Bot", "login": "coderabbitai"}
    return {"id": f"PRRT_{i}", "isResolved": False, "path": "a.go", "line": 10 + i,
            "comments": {"nodes": [{"author": author, "body": body}]}}


def auth_server(test: unittest.TestCase, repo: Path | None = None, moved: str = "") -> tuple[str, list[str]]:
    """Serves repo over dumb HTTP to gh's token only, else 401; with moved, /up/r redirects there.
    Returns its URL and the "repo credentials" each request sent."""
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            name = "/".join(path.split("/")[:3])
            auth = self.headers.get("Authorization", "")
            cred = base64.b64decode(auth[6:]).decode() if auth else ""
            seen.append(f"{name} {cred}")
            f = repo / path[len(name) + 1:] if repo else None
            body = f.read_bytes() if f and cred == "x-access-token:GHTOKEN" and f.is_file() else b""
            if moved and name == "/up/r":
                self.send_response(301)
                self.send_header("Location", moved + self.path[len(name):])
            elif f and cred == "x-access-token:GHTOKEN":
                self.send_response(200 if body else 404)
            else:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return f"http://127.0.0.1:{srv.server_address[1]}", seen


def disp(id_: str, action: str, **extra) -> dict:
    return {"id": id_, "action": action, "reason": f"{action} {id_}", "correctness": False, **extra}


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
        self.home = self.tmp / "home"
        reviewer = self.home / ".claude/plugins/marketplaces/hashim-workflows/scripts/codex-review.js"
        reviewer.parent.mkdir(parents=True)
        reviewer.write_text(REVIEWER)
        self.wt = self.tmp / "wt"
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.wt)], check=True, env=env)
        for cmd in (["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
                    ["remote", "add", "origin", str(self.wt)],
                    ["config", f"url.{self.wt}.insteadOf", "https://github.com/o/r"]):  # the PR's base repository
            subprocess.run(["git", "-C", str(self.wt), *cmd], check=True, env=env)

    def polls(self) -> int:
        return int((self.fake / "n").read_text())

    def snapshot(self, threads: list, contexts: list, older: list | None = None) -> str:
        commit = lambda oid, nodes: {"commit": {"oid": oid, "statusCheckRollup": {"contexts": {"nodes": nodes}}}}
        return json.dumps({"data": {"node": {"headRefOid": "a" * 40, "commits": {"nodes": [
            commit("b" * 40, older or []), commit("a" * 40, contexts)]}, "reviewThreads": {"nodes": threads}}}})

    def reviews(self) -> list[str]:
        """The arguments of each Codex review run."""
        log = self.fake / "codex.log"
        return log.read_text().splitlines() if log.exists() else []

    def mutations(self) -> list[str]:
        log = self.fake / "mutations.log"
        return log.read_text().splitlines() if log.exists() else []

    def run_workflow(self, threads: list, fixers: dict | None = None, deep: dict | None = None,
                     path: str | None = None, garble: bool = False, codex: dict | None = None,
                     contexts: list | None = None, older: list | None = None, size: dict | None = None,
                     nulls: list | None = None, moves: list | None = None, body: str = "", risk: dict | None = None,
                     codex_fail: list | None = None, gated_head: dict | None = None, aliases: str = "", zsh: bool = False, reviewer: str = "Codex", arbiter: dict | None = None, **args) -> dict:
        (self.fake / "body.md").write_text(body)
        (self.fake / "views").unlink(missing_ok=True)
        scen = {
            "args": {"wt": str(self.wt), "base": "main", "pr": "1", "gate": "true", "done": "x",
                     "skipSizeCheck": True, **args},
            "threads": threads[0] if threads else [], "fixers": fixers or {}, "deep": deep or {}, "fake": str(self.fake), "garble": garble,
            "codex": codex or {}, "contexts": [CODERABBIT] if contexts is None else contexts,
            "older": older or [], "size": size, "nulls": nulls or [], "moves": moves or [], "risk": risk,
            "codexFail": codex_fail or [], "gatedHead": gated_head or {}, "reviewer": reviewer, "arbiter": arbiter, "aliases": aliases, "zsh": zsh, "home": str(self.home),
            "path": path or f"{self.bin}{os.pathsep}{os.environ['PATH']}",
        }
        (self.tmp / "scen.json").write_text(json.dumps(scen))
        (self.tmp / "harness.cjs").write_text(HARNESS)
        out = subprocess.run(["node", str(self.tmp / "harness.cjs"), str(WORKFLOW), str(self.tmp / "scen.json")],
                             check=True, capture_output=True, text=True,
                             env={**os.environ, "FAKE": str(self.fake), "GIT_CONFIG_GLOBAL": "/dev/null",
                                  "GIT_TERMINAL_PROMPT": "0"})
        return json.loads(out.stdout)

    def test_codex_host_runs_the_workflow_with_astra_and_opus(self) -> None:
        codex = self.bin / "codex"
        codex.write_text(r"""#!/usr/bin/env python3
import json, os, re, subprocess, sys
from pathlib import Path

def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]

def check_schema(s):
    if s["type"] == "object":
        assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
        for prop in s["properties"].values():
            check_schema(prop)
    if s["type"] == "array":
        check_schema(s["items"])

prompt = sys.stdin.read()
assert "240000 ms" not in prompt, "Claude-specific wait rule leaked to Codex host"
schema = json.loads(Path(arg("--output-schema")).read_text())
check_schema(schema)
props = schema["properties"]
assert "exitCode" not in props, "shell steps should run directly in Node, not via codex exec"
model, effort = "gpt-6.3-astra", "high"
if "smallestLines" in props:
    role = "size"
    assert arg("--sandbox") == "read-only"
    answer = dict(smallestLines=1, design="", elsewhere=False, where="", elsewhereLines=0, cuts=[])
elif "findings" in props:
    role = "deep"
    assert arg("--sandbox") == "read-only"
    first = not Path(os.environ["FAKE"], "deep-seen").exists()
    Path(os.environ["FAKE"], "deep-seen").write_text("1")
    answer = dict(findings=[
        dict(correctness=True, severity="P1", file="a.go", line=1, title="disputed", scenario="s", causedBy=""),
        dict(correctness=False, severity="P2", file="a.go", line=2, title="fixme", scenario="s", causedBy=""),
    ] if first else [])
elif "dispositions" in props:
    role = "fixer"
    assert "--sandbox" not in sys.argv
    wt = Path(arg("-C"))
    (wt / "a.go").write_text("fixed\n")
    subprocess.run(["git", "-C", str(wt), "add", "a.go"], check=True)
    subprocess.run(["git", "-C", str(wt), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "fix"], check=True)
    subprocess.run(["git", "-C", str(wt), "push", "-q"], check=True)
    head = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()
    Path(os.environ["FAKE"], "head").write_text(head)
    threads = Path(os.environ["FAKE"], "threads.json")
    threads.write_text(re.sub(r'"headRefOid":\s*"[0-9a-f]{40}"', f'"headRefOid": "{head}"', threads.read_text()))
    answer = dict(outcome="done", reason="ok", head=head, dispositions=[
        dict(id="D1.1", correctness=True, action="rejected", reason="not real", test="", causedBy=""),
        dict(id="D1.2", correctness=False, action="fixed", reason="fixed", test="t", causedBy=""),
    ])
elif "results" in props:
    role = "closure"
    ids = list(dict.fromkeys(re.findall(r'"id":"([^"]+)"', prompt)))
    answer = dict(results=[dict(id=i, closed=True, reason="ok") for i in ids])
elif "verdict" in props:
    role = "arbiter"
    answer = dict(verdict="rejection-valid", reason="confirmed")
else:
    raise AssertionError(f"unexpected schema: {props}")
assert arg("-m") == model and arg("-c") == f'model_reasoning_effort="{effort}"'
with Path(os.environ["FAKE"], "roles").open("a") as log:
    print(role, file=log)
Path(arg("-o")).write_text(json.dumps(answer))
""")
        codex.chmod(0o755)
        claude = self.bin / "claude"
        claude.write_text("""#!/bin/sh
[ "$2" = --model ] && [ "$3" = claude-opus-5-5 ] && [ "$5" = high ] || exit 1
echo review >> "$FAKE/roles"
jq -n --arg head "$(git rev-parse HEAD)" '{structured_output: {head: $head, risky: true, risk: "state", findings: []}}'
""")
        claude.chmod(0o755)
        subprocess.run(["git", "-C", self.wt, "fetch", "origin"], check=True, capture_output=True)
        subprocess.run(["git", "-C", self.wt, "branch", "-u", "origin/main"], check=True, capture_output=True)
        head = subprocess.check_output(["git", "-C", self.wt, "rev-parse", "HEAD"], text=True).strip()
        (self.fake / "head").write_text(head)
        (self.fake / "threads.json").write_text(self.snapshot([], []).replace("a" * 40, head))
        args = dict(wt=str(self.wt), base="main", pr=1, gate="true", done="x")
        env = {**os.environ, "FAKE": str(self.fake), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "HOME": str(self.home), "GIT_CONFIG_GLOBAL": "/dev/null"}
        run = subprocess.run(["node", ROOT / "scripts/converge-pr.js"], input=json.dumps(args), text=True,
                             env=env, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        self.assertEqual(set((self.fake / "roles").read_text().splitlines()), {"review", "size", "deep", "fixer", "closure", "arbiter"})
        self.assertTrue(json.loads(run.stdout)["ready"])
        final_head = subprocess.check_output(["git", "-C", self.wt, "rev-parse", "HEAD"], text=True).strip()
        body = (self.fake / "body.md").read_text()
        self.assertIn("gpt-6.3-astra 2", body)
        self.assertIn(f"Clean head: {final_head}", body)
        self.assertIn("Claude Opus 5.5 (high) 0", body)

        (self.bin / "gh").write_text("#!/bin/sh\necho 'network denied' >&2\nexit 1\n")
        denied = subprocess.run(["node", ROOT / "scripts/converge-pr.js"], input=json.dumps(args), text=True,
                                env=env, capture_output=True)
        self.assertEqual(denied.returncode, 1)
        self.assertIn("network denied", json.loads(denied.stdout)["handBack"])
        self.assertIn("standalone codex exec", denied.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), body)

    def test_codex_host_sigterm_kills_active_codex_child_and_cleans_tmpdir(self) -> None:
        codex = self.bin / "codex"
        codex.write_text(r"""#!/usr/bin/env python3
import json, os, signal, sys
from pathlib import Path
spec = Path(sys.argv[sys.argv.index("--output-schema") + 1])
tmp = Path(os.environ["FAKE"], "codex.started.tmp")
tmp.write_text(json.dumps({"pid": os.getpid(), "dir": str(spec.parent)}))
os.replace(tmp, Path(os.environ["FAKE"], "codex.started"))
signal.pause()
""")
        codex.chmod(0o755)
        claude = self.bin / "claude"
        claude.write_text('#!/bin/sh\njq -n --arg head "$(git rev-parse HEAD)" \'{structured_output: {head: $head, risky: true, risk: "state", findings: []}}\'\n')
        claude.chmod(0o755)
        subprocess.run(["git", "-C", self.wt, "fetch", "origin"], check=True, capture_output=True)
        subprocess.run(["git", "-C", self.wt, "branch", "-u", "origin/main"], check=True, capture_output=True)
        head = subprocess.check_output(["git", "-C", self.wt, "rev-parse", "HEAD"], text=True).strip()
        (self.fake / "head").write_text(head)
        (self.fake / "threads.json").write_text(self.snapshot([], []).replace("a" * 40, head))
        args = dict(wt=str(self.wt), base="main", pr=1, gate="true", done="x", skipSizeCheck=True)
        env = {**os.environ, "FAKE": str(self.fake), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "HOME": str(self.home), "GIT_CONFIG_GLOBAL": "/dev/null"}
        proc = subprocess.Popen(["node", ROOT / "scripts/converge-pr.js"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        started = self.fake / "codex.started"
        codex_pid = None
        try:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(args))
            proc.stdin.close()
            deadline = time.monotonic() + 10
            while not started.exists() and time.monotonic() < deadline:
                if proc.poll() is not None:
                    self.fail(f"runner exited early ({proc.returncode}): {proc.stderr.read() if proc.stderr else ''}")
                time.sleep(0.05)
            self.assertTrue(started.exists(), "codex child never started")
            info = json.loads(started.read_text())
            codex_pid = info["pid"]
            proc.terminate()
            self.assertEqual(proc.wait(timeout=5), 143)
            self.assertFalse(Path(info["dir"]).exists(), "codex temp dir leaked after SIGTERM")
            dead_deadline = time.monotonic() + 3
            alive = True
            while time.monotonic() < dead_deadline:
                try:
                    os.kill(codex_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"orphaned codex child {codex_pid} survived SIGTERM")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdout, proc.stderr):
                if stream:
                    stream.close()
            if codex_pid is not None:
                try:
                    os.killpg(codex_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_invalid_arbitration_cannot_clear_a_disputed_p1(self) -> None:
        for reply in ({}, {"verdict": "unknown", "reason": "?"}, {"verdict": "rejection-valid", "reason": " "}):
            with self.subTest(reply=reply):
                out = self.run_workflow(
                    [[]], deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                    fixers={"fixer r1": {"dispositions": [disp("D1.1", "rejected")]}}, arbiter=reply,
                )
                result = out["result"]
                self.assertFalse(result["ready"])
                self.assertIn("arbiter D1.1", result["handBack"])
                self.assertEqual([f["id"] for f in result["open"]], ["D1.1"])
                self.assertIn("Clean head: none yet", result["review"])

    def test_failed_arbitration_does_not_publish_partial_closures(self) -> None:
        bug = {"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}
        out = self.run_workflow(
            [[]], deep={"1": [bug, {**bug, "title": "other"}]}, arbiter={},
            fixers={"fixer r1": {"dispositions": [disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]}},
        )
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(out["result"]["fixed"], [])
        self.assertEqual([f["id"] for f in out["result"]["open"]], ["D1.1", "D1.2"])

    def test_handoff_renders_findings_and_independent_review_status(self) -> None:
        bug = {"severity": "P1", "file": "a.go", "title": "loses the edit", "scenario": "edit a cell"}
        wrong = {**bug, "severity": "P2", "title": "misreads the edit"}
        note = {**bug, "severity": "P3", "title": "duplicated | separator"}
        out = self.run_workflow(
            [[]], deep={"1": [bug, wrong, note], "2": [note]},
            fixers={"fixer r1": {"commit": True, "dispositions": [
                disp("D1.1", "fixed", test="test edit"), disp("D1.2", "rejected"),
            ]}},
        )
        result = out["result"]
        self.assertTrue(result["ready"], result)
        handoff = result["handoff"]
        self.assertTrue(handoff.startswith("**Independent reviewer status**"))
        self.assertIn(f"Last whole-PR review: Codex at `{'a' * 40}`, 0 finding(s).", handoff)
        self.assertIn(f"Last partial review: Codex at `{'1' * 40}`", handoff)
        self.assertIn("| Finding | Status | Was it right? |", handoff)
        self.assertIn("| P1 loses the edit (a.go) | Fixed | ok |", handoff)
        self.assertIn("| P2 misreads the edit (a.go) | Rejected | rejected D1.2 |", handoff)
        self.assertIn("| P3 duplicated &#124; separator (a.go) | Follow-up (reported twice or more) |", handoff)
        self.assertEqual(handoff.count("duplicated &#124; separator"), 1)

    def test_handoff_includes_open_bot_findings(self) -> None:
        result = self.run_workflow([[thread(1, "_Major_ \n\n**Race**")]])["result"]
        self.assertFalse(result["ready"])
        self.assertIn("| P1 Race (a.go:11) | Open | Still unresolved. |", result["handoff"])
        self.assertIn("unresolved P0/P1 bot thread", result["handoff"])

    def test_handoff_keeps_report_when_deep_review_fails(self) -> None:
        bug = {"severity": "P1", "file": "a.go", "title": "drops data", "scenario": "saving drops data"}
        result = self.run_workflow([[]], codex={"1": [bug]}, nulls=["deep review r1"])["result"]
        self.assertFalse(result["ready"])
        self.assertIn("| P1 drops data (a.go) | Open | Still unresolved. |", result["handoff"])

    def test_handoff_keeps_completed_deep_findings_when_independent_review_fails(self) -> None:
        bug = {"severity": "P1", "correctness": True, "file": "a.go", "title": "drops data", "scenario": "saving drops data"}
        result = self.run_workflow(
            [[]], base=self.size_repo(extra=55), deep={"1": [bug]}, codex_fail=["codex r1"],
        )["result"]
        self.assertFalse(result["ready"])
        self.assertIn("| P1 drops data (a.go) | Open | Still unresolved. |", result["handoff"])
        self.assertEqual([f["title"] for f in result["open"]], ["drops data"])
        self.assertIn(": [correctness] drops data", result["review"])

    def test_handoff_distinguishes_a_shared_title_at_different_lines(self) -> None:
        report = {"severity": "P2", "file": "a.go", "title": "loses the edit", "scenario": "edit a cell"}
        result = self.run_workflow(
            [[]], codex={"1": [{**report, "line": 2}, {**report, "line": 9}]},
            nulls=["fixer r1"],
        )["result"]
        self.assertFalse(result["ready"])
        self.assertIn("| P2 loses the edit (a.go:2) | Open |", result["handoff"])
        self.assertIn("| P2 loses the edit (a.go:9) | Open |", result["handoff"])
        self.assertNotIn("reported twice", result["handoff"])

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

    def test_reverting_a_low_priority_correctness_fix_reopens_it(self) -> None:
        out = self.run_workflow([[thread(1, "**Undo**")]],
                                deep={"1": [{"severity": "P3", "correctness": True, "file": "a.go", "title": "loss", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "bot fixer": {"commit": True, "dispositions": [disp("B1", "reverted", causedBy="D1.1")]}})
        self.assertFalse(out["result"]["ready"])
        self.assertEqual([f["id"] for f in out["result"]["open"]], ["D1.1"])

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

    def test_bot_priority_alone_cannot_clear_a_correctness_finding(self) -> None:
        out = self.run_workflow([[thread(1, "_🧹 Nitpick_\n\n**Lost write**")]], replyBots=True,
                                fixers={"bot fixer": {"dispositions": [disp("B1", "follow-up", correctness=True)]}})
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(self.mutations(), [])

    def test_cosmetic_bot_nits_are_listed_after_triage(self) -> None:
        out = self.run_workflow([[thread(1, "_🧹 Nitpick_ | _🔵 Trivial_\n\n**Rename x**")]], replyBots=True,
                                fixers={"bot fixer": {"dispositions": [disp("B1", "follow-up")]}})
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

    def test_bot_fix_head_is_the_clean_head(self) -> None:
        out = self.run_workflow([[thread(1, "**A**"), thread(2, "_🧹 Nitpick_\n\n**Rename y**")]],
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t"),
                                                                                    disp("B2", "follow-up")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertTrue(any("Rename y" in f for f in out["result"]["followUps"]))
        # The record names the head the bot fix moved to, which the closure check verified.
        self.assertIn("Clean head: " + "1" * 40 + "\n", (self.fake / "body.md").read_text())
        # The bots were read before that fix, so the report claims nothing about them on it.
        self.assertEqual(out["result"]["bots"][-1], "Not read on " + "1" * 40 + ": the bot fix came after the bot read")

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
        self.assertFalse(any(c.startswith(("codex r", "deep review")) for c in out["calls"]))
        self.assertEqual((self.fake / "body.md").read_text(), saved)

    def test_failure_returns_the_rounds_used(self) -> None:
        out = self.run_workflow([[]], codex_fail=["codex r2"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "exploit-steps"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertNotIn("error", out)
        self.assertEqual(r["roundsUsed"], 1)
        self.assertIn("codex r2 failed (exit 3)", r["handBack"])
        self.assertEqual([f["id"] for f in r["open"]], ["D1.1"])
        posted = (self.fake / "body.md").read_text()
        self.assertIn("Handed back: failed: codex r2 failed (exit 3)\nClean head: none yet\n", posted)
        self.assertIn("- D1.1 P1 a.go: bug\n", posted)
        self.assertIn("secret-dsn", r["handBack"])
        for private in ("secret-dsn", "exploit-steps"):
            self.assertNotIn(private, posted)

    def test_a_failed_gate_hands_back_before_any_round(self) -> None:
        out = self.run_workflow([[]], gate="echo secret-dsn; false")
        r = out["result"]
        self.assertEqual(r["roundsUsed"], 0)
        self.assertIn("codex r1 failed (exit 1): gate failed", r["handBack"])
        self.assertIn("secret-dsn", r["handBack"])
        self.assertEqual(self.reviews(), [])
        self.assertNotIn("secret-dsn", (self.fake / "body.md").read_text())

    def test_a_failed_body_read_or_write_hands_back_and_keeps_the_body(self) -> None:
        for fail in ("view.fail", "edit.fail"):
            (self.fake / fail).write_text("2")
            r = self.run_workflow([[]], body="Intro\n")["result"]
            self.assertFalse(r["ready"], r)
            self.assertIn("save the returned review", r["handBack"])
            self.assertIn("Rounds used: 1 of 3. Ready.", r["review"])
            self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")
            (self.fake / fail).unlink()

    def test_a_push_during_the_ready_write_is_not_recorded_ready(self) -> None:
        (self.fake / "edit.moves").touch()
        r = self.run_workflow([[]])["result"]
        self.assertFalse(r["ready"], r)
        self.assertIn("moved to " + "e" * 40, r["handBack"])
        self.assertIn("Clean head: none yet\n", (self.fake / "body.md").read_text())

    def test_a_review_of_another_commit_than_the_gated_one_is_refused(self) -> None:
        # HEAD moved between the gate and the review: the reviewed head never passed the gate.
        r = self.run_workflow([[]], gated_head={"codex r1": "c" * 40})["result"]
        self.assertFalse(r["ready"], r)
        self.assertIn("codex r1 reviewed " + "a" * 40 + ", but the gate passed on " + "c" * 40, r["handBack"])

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
        # A count pasted after the section, and a body GitHub saved with CRLF, do not override the section's.
        text = (text + "Rounds used: 0 of 3\n").replace("\n", "\r\n")
        out = self.run_workflow([[]], body=text)
        self.assertEqual(body.read_bytes(), text.encode())
        self.assertIn("already used 3", out["result"]["handBack"])
        self.assertFalse(any(c.startswith(("codex r", "deep review", "write PR body")) for c in out["calls"]))
        # A legacy count outside a marked section that holds none still stops the run.
        out = self.run_workflow([[]], body="Rounds used: 3 of 3\n\n<!-- converge-pr:review:start -->\npending\n<!-- converge-pr:review:end -->\n")
        self.assertIn("already used 3", out["result"].get("handBack", ""))
        self.assertFalse(any(c.startswith(("codex r", "deep review")) for c in out["calls"]))

    def test_round_three_records_the_gated_commit_it_checked(self) -> None:
        out = self.run_workflow([[]], moves=["closure r2"],
                                deep={"1": [{"severity": "P2", "file": "a.go", "title": "a", "scenario": "s"}],
                                      "2": [{"severity": "P2", "file": "a.go", "title": "b", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "fixer r2": {"commit": True, "dispositions": [disp("D2.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertIn("worktree add --detach <tmp> " + "2" * 40, out["prompts"]["closure r2"])
        self.assertIn("any new correctness risk for a permitted caller", out["prompts"]["closure r2"])
        self.assertEqual(r["reviewedHead"], "2" * 40)
        self.assertIn("Round 3 (verify only) at 222222222222", r["review"])
        self.assertIn("the PR head is " + "f" * 40 + ", not the reviewed " + "2" * 40, r["handBack"])

    def test_failed_closure_keeps_a_reopened_finding_open(self) -> None:
        out = self.run_workflow([[]], nulls=["closure r2"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}],
                                      "2": [{"severity": "P2", "file": "a.go", "title": "fix broke", "scenario": "s", "causedBy": "D1.1"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "fixer r2": {"commit": True, "dispositions": [disp("D2.1", "reverted", causedBy="D1.1")]}})
        r = out["result"]
        self.assertIn("closure r2", r["handBack"])
        self.assertIn("D1.1", [f["id"] for f in r["open"]])

    def test_bot_read_retries_a_failed_query_once_and_never_waits(self) -> None:
        (self.fake / "q1.json").write_text("")
        (self.fake / "q2.json").write_text(self.snapshot([], [{**CODERABBIT, "state": "PENDING"}]))
        out = self.run_workflow([[]])
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(self.polls(), 2)
        self.assertEqual(out["result"]["bots"], ["CodeRabbit: still pending"])

    def test_a_failed_bot_read_hands_back(self) -> None:
        for n in range(1, 4):
            (self.fake / f"q{n}.json").write_text("")
        out = self.run_workflow([[]])
        self.assertFalse(out["result"]["ready"])
        self.assertIn("bot read failed", out["result"]["handBack"])

    def test_thread_pages_from_different_heads_are_refetched(self) -> None:
        moved = self.snapshot([thread(2, "**B**")], [CODERABBIT]).replace("a" * 40, "c" * 40)
        (self.fake / "q1.json").write_text(self.snapshot([thread(1, "**A**")], [CODERABBIT]) + moved)
        out = self.run_workflow([[]])
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(self.polls(), 2)

    def test_bot_without_a_result_on_head_is_listed_silent(self) -> None:
        out = self.run_workflow([[]], contexts=[], older=[CODERABBIT])
        self.assertTrue(out["result"]["ready"])
        self.assertEqual(self.polls(), 1)
        self.assertEqual(out["result"]["bots"], ["CodeRabbit: no result on the head yet"])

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

    def test_correctness_at_p3_requires_evidence_from_both_reviewers(self) -> None:
        nit = {"severity": "P3", "correctness": False, "file": "a.go", "title": "nit", "scenario": "s"}
        risk = {**nit, "correctness": True, "title": "A second record overwrites the first"}
        out = self.run_workflow([[]], codex={"1": [nit] * 10 + [risk]}, deep={"1": [risk]},
                                fixers={"fixer r1": {"dispositions": [disp("C1.11", "rejected"), disp("D1.1", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(sorted(c for c in out["calls"] if c.startswith("arbiter")), ["arbiter C1.11", "arbiter D1.1"])
        self.assertIn("[correctness] A second record overwrites the first", out["result"]["review"])
        self.assertEqual(len(out["result"]["followUps"]), 10)

    def test_standalone_risk_survives_a_cache_miss(self) -> None:
        body = ("<!-- converge-pr:review:start -->\n### Review\n"
                "- [P3] [correctness] Shared records overlap (a.go:3)\nClean head: none yet\n"
                "<!-- converge-pr:review:end -->\n")
        failed = self.run_workflow([[]], body=body, codex_fail=["codex r1"])
        self.assertFalse(failed["result"]["ready"])
        self.assertEqual((self.fake / "body.md").read_text(), body)
        out = self.run_workflow([[]], body=body, risk={"risky": False, "reason": "none"},
                                fixers={"fixer r1": {"outcome": "blocked"}})
        self.assertFalse(out["result"]["ready"])
        self.assertIn("Shared records overlap", out["prompts"]["fixer r1"])
        self.assertIn("Shared records overlap", out["result"]["review"])

    def test_the_fixer_can_identify_a_missed_correctness_risk(self) -> None:
        out = self.run_workflow([[]], deep={"1": [{"severity": "P2", "file": "a.go", "title": "loss", "scenario": "s"}]},
                                fixers={"fixer r1": {"dispositions": [disp("D1.1", "rejected", correctness=True)]}})
        self.assertIn("arbiter D1.1", out["calls"])

    def test_a_correctness_follow_up_cannot_clear_the_head(self) -> None:
        risk = {"severity": "P3", "correctness": True, "file": "a.go", "title": "Adjacent data overwritten", "scenario": "s"}
        out = self.run_workflow([[]], codex={"1": [risk]},
                                fixers={"fixer r1": {"dispositions": [disp("C1.1", "follow-up")]},
                                        "fixer r2": {"outcome": "blocked"}})
        self.assertFalse(out["result"]["ready"], out)
        self.assertIn("Clean head: none yet", out["result"]["review"])
        self.assertIn("[correctness] Adjacent data overwritten", out["result"]["review"])

    def test_round_two_reviewer_sees_rejections(self) -> None:
        out = self.run_workflow([[]], deep={"1": [{"severity": "P2", "file": "a.go", "title": "a", "scenario": "s"},
                                                  {"severity": "P2", "file": "a.go", "title": "b", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [
                                    disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]}})
        self.assertIn("D1.2 P2 a.go: b: rejected D1.2", out["prompts"]["deep review r2"])

    def test_every_judging_agent_is_told_to_keep_waits_under_the_cache_lifetime(self) -> None:
        out = self.run_workflow([[thread(1, "**A**")]], base=self.size_repo(), skipSizeCheck=False, size={**SIZE, "smallestLines": 1},
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "a", "scenario": "s"},
                                            {"severity": "P1", "file": "a.go", "title": "b", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]},
                                        "bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        for label in ("size check", "deep review r1", "fixer r1", "closure r1", "arbiter D1.2", "bot fixer"):
            self.assertIn("240000 ms for foreground calls only", out["prompts"][label], label)
            self.assertIn("Confirm its final exit status", out["prompts"][label], label)

    def size_repo(self, extra: int = 0) -> str:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        git = lambda *a: subprocess.run(["git", "-C", str(self.wt), *a], check=True, env=env, capture_output=True, text=True).stdout
        (self.wt / "tests").mkdir()
        (self.wt / "tests" / "x_test.go").write_text("".join(f"line {i}\n" for i in range(100)))
        (self.wt / "a.go").write_text("a\n")
        (self.wt / "s.go").write_text("".join(f"src {i}\n" for i in range(50)))
        (self.wt / "e.go").write_text("last()")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        git("branch", "base")
        git("mv", "tests", "tests2")
        (self.wt / "c").mkdir()
        git("mv", "s.go", "c/s.go")
        (self.wt / "c" / "s.go").write_text("".join(f"src {i}\n" for i in range(10, 50)))
        (self.wt / "tests2" / "x_test.go").write_text("changed\n" + "".join(f"line {i}\n" for i in range(1, 100)))
        (self.wt / "a.go").write_text("a\nb\n" + "".join(f"src {i}\n" for i in range(10)) + "".join(f"x {i}\n" for i in range(extra)))
        git("commit", "-q", "-am", "head")
        self.git = git
        return "base"

    def test_renamed_and_moved_lines_are_counted_as_moved(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(), skipSizeCheck=False, size=SIZE)
        self.assertEqual(out["result"]["history"][:2], ["Not small: 1 non-test lines (1 added, 0 deleted, 50 moved; 2 files), changes state",
                                                        "Size check: 1 lines, smallest 100"])
        # A dropped "No newline at end of file" marker is an edit, not a move.
        (self.wt / "e.go").write_text("last()\n")
        self.git("commit", "-q", "-am", "eol")
        out = self.run_workflow([[]], base="base", skipSizeCheck=False, size=SIZE)
        self.assertIn("Not small: 3 non-test lines (2 added, 1 deleted, 50 moved; 3 files)", out["result"]["review"])
        # Moves pair whole blocks: 27 copies of A and one B becoming one A and 27 Bs in another file is 56 edits,
        # and an exact rename of a short file is a move. A large rename counts in linear time.
        A, B = "aaaaaaaaaaaaaaaaaaaaaaaaaa line A\n", "bbbbbbbbbbbbbbbbbbbbbbbbbb line B\n"
        (self.wt / "x.go").write_text(A * 27 + B)
        (self.wt / "p.go").write_text("package p\n")
        (self.wt / "big.go").write_text("".join(f"src {i}\n" for i in range(300000)))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "dup")
        self.git("branch", "base2")
        self.git("rm", "-q", "x.go")
        (self.wt / "y.go").write_text(A + B * 27)
        self.git("mv", "p.go", "q.go")
        self.git("mv", "big.go", "big2.go")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "swap")
        out = self.run_workflow([[]], base="base2", skipSizeCheck=False, size=SIZE)
        self.assertIn("Not small: 56 non-test lines (28 added, 28 deleted, 300001 moved; 4 files)", out["result"]["review"])

    def test_shared_boilerplate_is_not_a_move(self) -> None:
        # A guard shared by a deleted function and an unrelated new one is an edit; a moved run of 8 lines is a move.
        self.size_repo()
        guard = "\tif err != nil {\n\t\treturn nil, err\n\t}\n\treturn v, nil\n"
        moved = "".join(f"\tstep{i}()\n" for i in range(8))
        (self.wt / "f.go").write_text(f"func f() {{\n\tv, err := f1()\n{guard}}}\nfunc m() {{\n{moved}}}\n")
        (self.wt / "g.go").write_text("package g\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "guards")
        self.git("branch", "base3")
        (self.wt / "f.go").write_text("func m() {\n}\n")
        (self.wt / "g.go").write_text(f"package g\nfunc g() {{\n\tv, err := g1()\n{guard}}}\nfunc n() {{\n{moved}}}\n")
        self.git("commit", "-q", "-am", "swap")
        out = self.run_workflow([[]], base="base3", skipSizeCheck=False, size=SIZE)
        self.assertIn("Not small: 16 non-test lines (9 added, 7 deleted, 8 moved; 2 files)", out["result"]["review"])

    def test_moved_runs_pair_with_their_longest_match_and_stop_at_context(self) -> None:
        self.size_repo()
        setup = "".join(f"\tsetup{i}()\n" for i in range(8))
        handler = lambda name: setup + "".join(f"\t{name}{i}()\n" for i in range(4))
        (self.wt / "s1.go").write_text("keep1()\n" + handler("a"))
        (self.wt / "s2.go").write_text("keep2()\n" + handler("b"))
        # An intact 8-line block does not take the prefix of a longer intact block that starts with the same lines.
        short = "".join(f"\tx{i}()\n" for i in range(8))
        long_ = short + "".join(f"\ty{i}()\n" for i in range(7))
        (self.wt / "s3.go").write_text("keep3()\n" + long_)
        (self.wt / "s4.go").write_text("keep4()\n" + short)
        # Nor does it take the suffix of a run that is itself moved later.
        p = "".join(f"\tp{i}()\n" for i in range(8))
        z = "".join(f"\tz{i}()\n" for i in range(7))
        (self.wt / "s5.go").write_text("keep5()\n" + p + "\tq()\n")
        (self.wt / "s6.go").write_text("keep6()\n" + z + p)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "handlers")
        self.git("branch", "base4")
        (self.wt / "s1.go").write_text("keep1()\n")
        (self.wt / "s2.go").write_text("keep2()\n")
        (self.wt / "d1.go").write_text(handler("b"))
        (self.wt / "d2.go").write_text(handler("a"))
        (self.wt / "s3.go").write_text("keep3()\n")
        (self.wt / "s4.go").write_text("keep4()\n")
        (self.wt / "d3.go").write_text(short)
        (self.wt / "d4.go").write_text(long_)
        (self.wt / "s5.go").write_text("keep5()\n")
        (self.wt / "s6.go").write_text("keep6()\n")
        (self.wt / "d5.go").write_text(p)
        (self.wt / "d6.go").write_text(z + p)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "move")
        out = self.run_workflow([[]], base="base4", skipSizeCheck=False, size=SIZE)
        self.assertIn("Not small: 1 non-test lines (0 added, 1 deleted, 70 moved; 12 files)", out["result"]["review"])
        # An unchanged blank row between two short guards keeps them apart, whatever the user's diff settings.
        g1, g2 = "\tif a {\n\t\treturn 1\n\t}\n\tdone()\n", "\tif b {\n\t\treturn 2\n\t}\n\tdone()\n"
        (self.wt / "f.go").write_text(f"func f() {{\n{g1}\n{g2}}}\n")
        (self.wt / "g.go").write_text("func g() {\n\n}\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "guards")
        self.git("branch", "base5")
        (self.wt / "f.go").write_text("func f() {\n\n}\n")
        (self.wt / "g.go").write_text(f"func g() {{\n{g1}\n{g2}}}\n")
        self.git("commit", "-q", "-am", "swap")
        self.git("config", "diff.interHunkContext", "1")
        self.git("config", "diff.suppressBlankEmpty", "true")
        out = self.run_workflow([[]], base="base5", skipSizeCheck=False, size=SIZE)
        self.assertIn("Not small: 16 non-test lines (8 added, 8 deleted, 0 moved; 2 files)", out["result"]["review"])

    def test_elsewhere_hands_back_only_when_much_smaller(self) -> None:
        base = self.size_repo()
        size = {**SIZE, "elsewhere": True, "where": "the API", "elsewhereLines": 1}
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size=size)
        self.assertTrue(out["result"]["ready"], out["result"])
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size={**size, "elsewhereLines": 0}, budget={"files": 1, "concepts": 0})
        self.assertIn("belongs elsewhere", out["result"]["handBack"])
        self.assertIn("Budget: 1 files, 0 new concepts planned; 1 lines, 2 files at review; size check's estimate 100 lines.", out["result"]["review"])

    def test_budget_is_optional_and_never_stops_the_run(self) -> None:
        base = self.size_repo(extra=50)
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size={**SIZE, "smallestLines": 40})
        self.assertTrue(out["result"]["ready"], out)
        self.assertNotIn("Budget:", out["result"]["review"])
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size={**SIZE, "smallestLines": 40}, budget={"lines": 10, "files": 1})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn("Budget: 10 lines, 1 files planned; 51 lines, 2 files at review; size check's estimate 40 lines.", out["result"]["review"])
        self.assertNotIn("Over budget", out["result"]["review"])

    def test_size_rewrite_runs_once_and_a_refusal_goes_to_round_one(self) -> None:
        base = self.size_repo(extra=50)
        size = {**SIZE, "smallestLines": 20, "design": "inline the helper",
                "cuts": [{"file": "a.go", "title": "drop x", "scenario": "s"}]}
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size=size,
                                fixers={"size rewrite": {"commit": True, "dispositions": [disp("size", "fixed")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        # Both reviews ran beside the size check and run again on the rewritten head.
        self.assertLess(out["calls"].index("size rewrite"), out["calls"].index("codex r1 after rewrite"))
        self.assertEqual(out["calls"].count("deep review r1"), 2)
        self.assertNotIn("fixer r1", out["calls"])  # the rewrite replaces the cuts
        # Anything short of one confirmed, committed rewrite sends the proposal and every separate cut to round 1.
        r1 = {"dispositions": [disp("S1", "rejected"), disp("S2", "rejected")]}
        for refusal, why in (({"dispositions": [disp("size", "rejected")]}, "rejected: rejected size"),
                             ({"outcome": "blocked", "reason": "drops done line 2"}, "blocked: drops done line 2"),
                             ({"dispositions": [disp("size", "fixed")]}, "fixed: fixed size"),
                             ({"commit": True, "dispositions": []}, "no disposition"),
                             ({"commit": True, "dispositions": [disp("other", "fixed")]}, "fixed: fixed other")):
            out = self.run_workflow([[]], base=base, skipSizeCheck=False, size=size,
                                    fixers={"size rewrite": refusal, "fixer r1": r1})
            self.assertTrue(out["result"]["ready"], (why, out["result"]))
            self.assertIn("fixer r1", out["calls"], why)
            judged = out["prompts"]["fixer r1"]
            self.assertIn('"id": "S1"', judged)
            self.assertIn('"severity": "P2"', judged)
            self.assertIn(f"inline the helper [rewrite refused: {why}]", judged)
            self.assertIn('"title": "Needless complexity: drop x"', judged)

    def test_rewrite_keeps_both_reviewers_correctness_findings(self) -> None:
        risk = {"severity": "P3", "correctness": True, "file": "a.go", "title": "overlap", "scenario": "s"}
        out = self.run_workflow([[]], base=self.size_repo(extra=47), skipSizeCheck=False, size={**SIZE, "smallestLines": 20},
                                codex={"1": [risk]}, deep={"1": [{**risk, "title": "retained result"}]},
                                fixers={"size rewrite": {"commit": True, "dispositions": [disp("size", "fixed")]},
                                        "fixer r1": {"dispositions": [disp("C1a.1", "rejected"), disp("D1a.1", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        for id_ in ("C1a.1", "D1a.1"):
            self.assertIn(f"arbiter {id_}", out["calls"])
            self.assertIn('"before":"' + "a" * 40 + '"', out["prompts"][f"arbiter {id_}"])
        self.assertIn("converge-codex-r1.json", out["prompts"]["arbiter C1a.1"])
        self.assertIn("retained result", out["prompts"]["arbiter D1a.1"])

    def test_failed_rewrite_retry_preserves_original_correctness_findings(self) -> None:
        prior_body = ("<!-- converge-pr:review:start -->\n### Review\n"
                      "- [P3] [correctness] Earlier standalone risk (b.go:9)\nClean head: none yet\n"
                      "<!-- converge-pr:review:end -->\n")
        risk = {"severity": "P3", "correctness": True, "file": "a.go", "title": "overlap", "scenario": "s"}
        failed = self.run_workflow([[]], base=self.size_repo(extra=47), body=prior_body, skipSizeCheck=False,
                                   size={**SIZE, "smallestLines": 20},
                                   codex={"1": [risk]}, deep={"1": [{**risk, "title": "retained result"}]},
                                   codex_fail=["codex r1 after rewrite"],
                                   fixers={"size rewrite": {"commit": True, "dispositions": [disp("size", "fixed")]}})
        self.assertFalse(failed["result"]["ready"])
        self.assertEqual(failed["result"]["roundsUsed"], 0)
        saved_body = (self.fake / "body.md").read_text()
        self.assertIn("overlap", saved_body)
        self.assertIn("retained result", saved_body)
        self.assertIn("Earlier standalone risk", saved_body)
        retried = self.run_workflow([[]], body=saved_body, risk={"risky": False, "reason": "none"},
                                    fixers={"fixer r1": {"outcome": "blocked"}})
        self.assertFalse(retried["result"]["ready"])
        self.assertIn("overlap", retried["prompts"]["fixer r1"])
        self.assertIn("retained result", retried["prompts"]["fixer r1"])
        self.assertIn("Earlier standalone risk", retried["prompts"]["fixer r1"])
        self.assertNotIn("(prior review)", retried["prompts"]["fixer r1"])

    def test_placement_handoff_preserves_prior_and_current_correctness_findings(self) -> None:
        prior_body = ("<!-- converge-pr:review:start -->\n### Review\n"
                      "- [P3] [correctness] Earlier standalone risk (b.go:9)\nClean head: none yet\n"
                      "<!-- converge-pr:review:end -->\n")
        current = {"severity": "P3", "correctness": True, "file": "a.go", "title": "current risk", "scenario": "s"}
        handed = self.run_workflow([[]], base=self.size_repo(), body=prior_body, skipSizeCheck=False,
                                   size={**SIZE, "elsewhere": True, "where": "the API", "elsewhereLines": 0},
                                   deep={"1": [current]})
        self.assertIn("belongs elsewhere", handed["result"]["handBack"])
        saved_body = (self.fake / "body.md").read_text()
        self.assertIn("Earlier standalone risk", saved_body)
        self.assertIn("current risk", saved_body)
        retried = self.run_workflow([[]], body=saved_body, risk={"risky": False, "reason": "none"},
                                    fixers={"fixer r1": {"outcome": "blocked"}})
        self.assertFalse(retried["result"]["ready"])
        self.assertIn("Earlier standalone risk", retried["prompts"]["fixer r1"])
        self.assertIn("current risk", retried["prompts"]["fixer r1"])

    def test_duplicate_dispositions_cannot_overwrite_correctness_classification(self) -> None:
        out = self.run_workflow(
            [[thread(1, "_🧹 Nitpick_\n\n**Lost write**")]],
            fixers={"bot fixer": {"dispositions": [
                disp("B1", "rejected", correctness=True),
                disp("B1", "follow-up", correctness=False),
            ]}},
        )
        self.assertFalse(out["result"]["ready"])
        self.assertIn("duplicated B1", out["result"]["handBack"])

    def test_a_failed_review_after_the_rewrite_keeps_its_disposition(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(extra=50), skipSizeCheck=False, size={**SIZE, "smallestLines": 20},
                                codex_fail=["codex r1 after rewrite"],
                                fixers={"size rewrite": {"commit": True, "outcome": "blocked", "reason": "half done"}})
        self.assertIn("codex r1 after rewrite failed", out["result"]["handBack"])
        self.assertIn("Size rewrite: blocked: half done.", out["result"]["review"])

    def test_no_size_finding_unless_the_estimate_is_smaller(self) -> None:
        cuts = [{"file": "a.go", "title": "drop x", "scenario": "s"}]
        base = self.size_repo(extra=50)
        for smallest in (51, 60):
            out = self.run_workflow([[]], base=base, skipSizeCheck=False, size={**SIZE, "smallestLines": smallest, "cuts": cuts})
            self.assertTrue(out["result"]["ready"], out["result"])
            self.assertNotIn("fixer r1", out["calls"])
        # A diff with no non-test lines has nothing to cut, whatever the estimate.
        self.git("checkout", "-q", "-b", "tests-only", base)
        (self.wt / "tests" / "y_test.go").write_text("t\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "test")
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, size={**SIZE, "smallestLines": 0, "cuts": cuts})
        self.assertIn("Not small: 0 non-test lines", out["result"]["review"])
        self.assertNotIn("size rewrite", out["calls"])
        self.assertNotIn("fixer r1", out["calls"])

    def test_smaller_cuts_reach_round_one_as_p2_findings(self) -> None:
        size = {**SIZE, "smallestLines": 40, "cuts": [{"file": "a.go", "title": "drop x", "scenario": "done line 1 holds"}]}
        out = self.run_workflow([[]], base=self.size_repo(extra=50), skipSizeCheck=False, size=size, done="buyers see the price",
                                deep={"1": [{"severity": "P2", "file": "a.go", "title": "a", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("S1", "fixed", test="go test ./..."), disp("D1.1", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertNotIn("size rewrite", out["calls"])
        judged = out["prompts"]["fixer r1"]
        self.assertIn('"title": "Needless complexity: drop x"', judged)
        # The judge checks the done lines and the PR body's required items, and proves a cut by the existing tests.
        self.assertIn("gives up nothing these done lines (buyers see the price) or the PR body's required items name", judged)
        self.assertIn("the existing tests pass", judged)
        self.assertIn("no old-code failure is expected", out["prompts"]["closure r1"])
        # Neither prompt also demands an old-code failure for a cut.
        self.assertIn("a \"Needless complexity\" fix keeps behavior, so name the existing tests", judged)
        self.assertIn('For any other \"fixed\", run its named test on both versions', out["prompts"]["closure r1"])
        self.assertIn("- S1 P2 a.go: Needless complexity: drop x (test: go test ./...)", out["result"]["review"])

    @unittest.skipUnless(shutil.which("zsh"), "needs zsh")
    def test_steps_run_in_zsh(self) -> None:
        # Agents' shells are often zsh, where an unmatched glob is an error, not itself.
        out = self.run_workflow([[thread(1, "**A**")]], base=self.size_repo(), skipSizeCheck=False, zsh=True,
                                size={**SIZE, "smallestLines": 1}, fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn("Not small: 1 non-test lines", out["result"]["review"])

    def test_the_record_names_the_reviewer_that_ran(self) -> None:
        out = self.run_workflow([[]], reviewer="Claude Opus (Codex over its limit)", codex={"1": [{"severity": "P3", "file": "a.go", "line": 0, "title": "nit", "scenario": "s"}]})
        self.assertIn("Round 1 at aaaaaaaaaaaa: Claude Opus (Codex over its limit) 1, Opus 0", out["result"]["review"])

    def test_small_clean_change_takes_four_agents(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(), skipSizeCheck=False, risk={"risky": False, "reason": "none"})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(out["calls"], ["fetch base", "codex r1", "read bots", "write PR body"])
        self.assertEqual(out["agentTypes"], {})  # a read-only agent type may refuse a step's fetch, marker or body write

    def test_small_low_risk_change_gets_one_round(self) -> None:
        base = self.size_repo()
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, risk={"risky": False, "reason": "none"},
                                codex={"1": [{"severity": "P2", "file": "a.go", "line": 1, "title": "a", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t")]}})
        r = out["result"]
        self.assertTrue(r["ready"], r)
        self.assertNotIn("size check", out["calls"])
        self.assertFalse(any(c.startswith(("deep review", "codex r2")) for c in out["calls"]), out["calls"])
        self.assertIn("closure r1", out["calls"])
        self.assertIn("codex-r1.json", out["prompts"]["fixer r1"])  # the fixer reads Codex's full finding there
        for want in ("Small change: 1 non-test lines (1 added, 0 deleted, 50 moved; 2 files), low risk (none); size check skipped, Codex review only, one round.",
                     "Verify (not counted) at 111111111111: nothing open.",
                     "Rounds used: 1 of 3. Ready.\nClean head: " + "1" * 40):
            self.assertIn(want, r["review"])
        # A risky change of the same size keeps the size check and the full rounds, and says why.
        out = self.run_workflow([[]], base=base, skipSizeCheck=False,
                                size={**SIZE, "smallestLines": 1})
        self.assertIn("size check", out["calls"])
        self.assertIn("Not small: 1 non-test lines (1 added, 0 deleted, 50 moved; 2 files), changes state.\nSize check: 1 lines", out["result"]["review"])

    def test_over_50_lines_is_never_small(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(extra=50), skipSizeCheck=False, risk={"risky": False, "reason": "none"},
                                size={**SIZE, "smallestLines": 51})
        self.assertIn("size check", out["calls"])
        self.assertIn("deep review r1", out["calls"])
        self.assertIn("Not small: 51 non-test lines (51 added, 0 deleted, 50 moved; 2 files), over 50.", out["result"]["review"])

    def test_base_is_the_fetched_remote_branch(self) -> None:
        self.size_repo()
        up = self.tmp / "up"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.wt), str(up)], check=True)
        subprocess.run(["git", "-C", str(self.wt), "remote", "set-url", "origin", str(up)], check=True)
        subprocess.run(["git", "-C", str(self.wt), "config", "--rename-section", f"url.{self.wt}", f"url.{up}"], check=True)
        git = lambda *a: subprocess.run(["git", "-C", str(self.wt), *a], check=True, capture_output=True, text=True).stdout.strip()
        sha = git("rev-parse", "base")
        git("branch", "-f", "base", "HEAD~2")  # weeks behind origin
        git("tag", "origin/base")  # shadows refs/remotes/origin/base
        git("config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")  # single-branch clone
        # Every fetch is followed by another one rewriting FETCH_HEAD; with net.fail, network calls after the first fail.
        wrap = self.tmp / "gitbin"
        wrap.mkdir()
        (wrap / "git").write_text(f"""#!/bin/bash
for a; do case "$a" in fetch|ls-remote)
  n=$(( $(cat "$FAKE/net" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/net"
  [ ! -f "$FAKE/net.fail" ] || [ $n = 1 ] || exit 128
  {shutil.which("git")} "$@"; s=$?; echo {git("rev-parse", "HEAD~2")} > {self.wt}/.git/FETCH_HEAD; exit $s;; esac; done
exec {shutil.which("git")} "$@"
""")
        (wrap / "git").chmod(0o755)
        path = f"{wrap}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}"
        out = self.run_workflow([[]], base="base", skipSizeCheck=False, risk={"risky": False, "reason": "none"}, path=path)
        self.assertIn("Small change: 1 non-test lines", out["result"]["review"])
        self.assertEqual(self.reviews()[-1].split()[0], sha)
        git("update-ref", "refs/remotes/origin/gone", "HEAD")  # cached after its deletion on origin
        subprocess.run(["git", "-C", str(up), "tag", "refs/heads/tagged", sha], check=True)  # a tag, not a branch
        for base in ("gone", "tagged", "main:refs/heads/topic"):
            out = self.run_workflow([[]], base=base, body="Intro\n", path=path)
            self.assertIn(f"base {base} is not a branch on https://github.com/o/r", out["result"]["handBack"])
            self.assertFalse(any(c.startswith(("codex r", "write PR body")) for c in out["calls"]))
        self.assertEqual(git("branch", "--list", "topic"), "")
        git("tag", "v1", sha)
        (self.fake / "net").unlink()
        (self.fake / "net.fail").touch()
        out = self.run_workflow([[]], base="v1", body="Intro\n", path=path)
        self.assertIn("failed: fetch base failed", out["result"]["handBack"])
        self.assertFalse(any(c.startswith(("codex r", "write PR body")) for c in out["calls"]))

    def test_fork_pr_base_comes_from_the_repo_it_targets(self) -> None:
        self.size_repo()
        git = lambda *a: subprocess.run(["git", "-C", str(self.wt), *a], check=True, capture_output=True, text=True).stdout.strip()
        fork, parent = self.tmp / "fork", self.tmp / "parent"
        for repo in (fork, parent):
            subprocess.run(["git", "clone", "-q", "--bare", str(self.wt), str(repo)], check=True)
        subprocess.run(["git", "-C", str(fork), "branch", "-f", "base", "base~1"], check=True)  # the fork's stale copy
        git("remote", "set-url", "origin", str(fork))
        git("config", f"url.{parent}.insteadOf", "https://github.com/up/r")
        (self.fake / "url").write_text("https://github.com/up/r/pull/7\n")
        out = self.run_workflow([[]], base="base", risk={"risky": False, "reason": "none"}, skipSizeCheck=False, size=SIZE)
        self.assertEqual(self.reviews()[-1].split()[0], git('rev-parse', 'base'))

    def test_base_fetch_tries_gits_own_credentials_then_gh_alone(self) -> None:
        url, seen = auth_server(self)
        (self.fake / "url").write_text(f"{url}/up/r/pull/7\n")
        git = lambda *a: subprocess.run(["git", "-C", str(self.wt), *a], check=True)
        git("config", "credential.helper", "")  # no keychain
        git("config", "--add", "credential.helper", "!f() { echo username=me; echo password=GITPASS; }; f")
        self.assertIn("fetch base failed", self.run_workflow([[]])["result"]["handBack"])
        self.assertEqual([s for s in seen if not s.endswith(" ")], ["/up/r me:GITPASS", "/up/r x-access-token:GHTOKEN"])
        git("config", "--unset-all", "credential.helper", "GITPASS")
        seen.clear()
        self.run_workflow([[]])
        self.assertEqual(set(seen), {"/up/r ", "/up/r x-access-token:GHTOKEN"})
        # Shell aliases for short names (oh-my-zsh has g=git) do not change which helper runs.
        seen.clear()
        self.run_workflow([[]], aliases="alias g=git n=git git_gh=false")
        self.assertEqual(set(seen), {"/up/r ", "/up/r x-access-token:GHTOKEN"})

    def test_gh_token_is_not_saved_by_gits_credential_store(self) -> None:
        self.size_repo()
        up = self.tmp / "up.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.wt), str(up)], check=True)
        subprocess.run(["git", "-C", str(up), "update-server-info"], check=True)
        url, seen = auth_server(self, repo=up)
        (self.fake / "url").write_text(f"{url}/up/r/pull/7\n")
        store = self.tmp / "store"
        self.git("config", "credential.helper", "")  # no keychain
        self.git("config", "--add", "credential.helper", f"store --file {store}")
        out = self.run_workflow([[]], base="base")
        self.assertEqual(self.reviews()[-1].split()[0], self.git('rev-parse', 'base').strip())
        self.assertFalse(store.exists() and "GHTOKEN" in store.read_text())

    def test_gh_token_stays_with_the_pr_repository(self) -> None:
        url, seen = auth_server(self, moved="/other/r")
        (self.fake / "url").write_text(f"{url}/up/r/pull/7\n")
        subprocess.run(["git", "-C", str(self.wt), "config", "credential.helper", ""], check=True)  # no keychain
        self.assertIn("fetch base failed", self.run_workflow([[]])["result"]["handBack"])
        self.assertIn("/other/r ", seen)
        self.assertNotIn("/other/r x-access-token:GHTOKEN", seen)

    def test_base_fetch_leaves_submodules_alone(self) -> None:
        url, seen = auth_server(self)
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        git = lambda d, *a: subprocess.run(["git", "-C", str(d), *a], check=True, env=env, capture_output=True, text=True).stdout.strip()
        sub, parent, clone = self.tmp / "sub", self.tmp / "parent", self.tmp / "clone"
        git(self.tmp, "init", "-q", "-b", "main", str(sub))
        git(sub, "commit", "-q", "--allow-empty", "-m", "s1")
        git(self.wt, "-c", "protocol.file.allow=always", "submodule", "-q", "add", str(sub), "sub")
        git(self.wt, "commit", "-q", "-m", "sub")
        git(self.wt, "branch", "base")
        git(self.tmp, "clone", "-q", "--bare", str(self.wt), str(parent))
        git(sub, "commit", "-q", "--allow-empty", "-m", "s2")  # a commit the worktree's submodule lacks
        git(self.tmp, "clone", "-q", "-b", "base", str(parent), str(clone))
        git(clone, "update-index", "--cacheinfo", f"160000,{git(sub, 'rev-parse', 'HEAD')},sub")
        git(clone, "commit", "-q", "-m", "bump")
        git(clone, "push", "-q", "origin", "base")
        git(self.wt / "sub", "remote", "set-url", "origin", f"{url}/sub")  # on another host
        git(self.wt, "config", f"url.{parent}.insteadOf", "https://github.com/up/r")
        (self.fake / "url").write_text("https://github.com/up/r/pull/7\n")
        out = self.run_workflow([[]], base="base")
        self.assertEqual(seen, [])
        self.assertEqual(self.reviews()[-1].split()[0], git(clone, 'rev-parse', 'HEAD'))

    def test_fetch_head_base_is_the_callers(self) -> None:
        self.size_repo()
        git = lambda *a: subprocess.run(["git", "-C", str(self.wt), *a], check=True, capture_output=True, text=True).stdout.strip()
        git("fetch", "-q", str(self.wt), "base")
        out = self.run_workflow([[]], base="FETCH_HEAD", risk={"risky": False, "reason": "none"}, skipSizeCheck=False)
        self.assertEqual(self.reviews()[-1].split()[0], git('rev-parse', 'base'))
        self.assertIn("Small change: 1 non-test lines", out["result"]["review"])

    def test_small_change_fixer_commit_with_no_fix_gets_round_two(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(), skipSizeCheck=False, risk={"risky": False, "reason": "none"},
                                codex={"1": [{"severity": "P2", "file": "a.go", "line": 1, "title": "a", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "rejected")]}})
        r = out["result"]
        self.assertIn("codex r2", out["calls"])
        self.assertNotIn("deep review r2", out["calls"])
        self.assertEqual(self.reviews()[-1].split()[3:], ["--since", "a" * 40])
        self.assertIn("Round 2 at 111111111111", r["review"])
        self.assertIn("Rounds used: 2 of 3. Ready.\nClean head: " + "1" * 40, r["review"])

    def test_a_fixer_head_that_fails_the_gate_is_not_ready(self) -> None:
        p2 = {"severity": "P2", "file": "a.go", "line": 1, "title": "a", "scenario": "s"}
        gate = 'test "$(git log -1 --format=%s)" != grow'
        out = self.run_workflow([[]], base=self.size_repo(), skipSizeCheck=False, risk={"risky": False, "reason": "none"}, gate=gate,
                                codex={"1": [p2]}, fixers={"fixer r1": {"commit": True, "grow": 1, "dispositions": [disp("C1.1", "fixed", test="t")]}})
        self.assertFalse(out["result"]["ready"], out["result"])
        self.assertIn("gate r1 failed (exit 1): gate failed", out["result"]["handBack"])
        self.git("reset", "-q", "--hard", "HEAD~1")
        out = self.run_workflow([[thread(1, "**A**")]], gate=gate,
                                fixers={"bot fixer": {"commit": True, "grow": 1, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertFalse(out["result"]["ready"], out["result"])
        self.assertIn("gate bots failed (exit 1): gate failed", out["result"]["handBack"])

    def test_a_slow_gate_leaves_the_review_wait_within_the_step(self) -> None:
        # A gate of 7 minutes: the review waits what is left of the step's 540 s, and exit 75 picks it up after.
        fakebin = self.tmp / "datebin"
        fakebin.mkdir()
        (fakebin / "date").write_text('#!/bin/sh\nn=$(cat "$FAKE/date" 2>/dev/null || echo 0); echo $((n + 1)) > "$FAKE/date"; echo $((n * 420))\n')
        (fakebin / "date").chmod(0o755)
        self.run_workflow([[]], path=f"{fakebin}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}")
        wait = self.reviews()[0].split()[1:3]
        self.assertEqual(wait[0], "--wait")
        self.assertLessEqual(int(wait[1]) + 420, 540)

    def test_many_long_codex_findings_survive_the_shell_step(self) -> None:
        findings = [{"severity": "P2", "file": "pkg/" + "deep/" * 30 + f"file{i}.go", "line": i, "title": f"finding {i} " + "x" * 300, "scenario": "s"}
                    for i in range(1, 26)]
        out = self.run_workflow([[]], codex={"1": findings},
                                fixers={"fixer r1": {"dispositions": [disp(f"C1.{i}", "rejected") for i in range(1, 26)]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        for i in range(1, 26):
            self.assertIn(f'"id": "C1.{i}"', out["prompts"]["fixer r1"])

    def test_small_change_that_grows_gets_round_two(self) -> None:
        base = self.size_repo()
        base_sha = subprocess.check_output(["git", "-C", str(self.wt), "rev-parse", base], text=True).strip()
        p2 = {"severity": "P2", "file": "a.go", "line": 1, "title": "a", "scenario": "s"}
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, risk={"risky": False, "reason": "none"},
                                codex={"1": [p2]}, fixers={"fixer r1": {"commit": True, "grow": 50, "dispositions": [disp("C1.1", "fixed", test="t")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn("deep review r2", out["calls"])
        self.assertIn(f"git diff {base_sha}...HEAD", out["prompts"]["deep review r2"])
        self.assertNotIn("a" * 40, out["prompts"]["deep review r2"])
        self.assertIn("No longer small after round 1 fixes: 51 non-test lines (51 added, 0 deleted, 50 moved; 2 files), over 50; round 2 adds the Opus review.", out["result"]["review"])
        self.assertIn("Rounds used: 2 of 3. Ready.", out["result"]["review"])

    def test_unclaimed_fix_that_grows_past_50_lines_gets_whole_head_deep_review(self) -> None:
        base = self.size_repo(extra=48)
        base_sha = subprocess.check_output(["git", "-C", str(self.wt), "rev-parse", base], text=True).strip()
        p2 = {"severity": "P2", "file": "a.go", "line": 1, "title": "a", "scenario": "s"}
        out = self.run_workflow([[]], base=base, skipSizeCheck=False, risk={"risky": False, "reason": "none"},
                                codex={"1": [p2]}, fixers={"fixer r1": {"commit": True, "grow": 2, "dispositions": [disp("C1.1", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn("deep review r2", out["calls"])
        self.assertIn(f"git diff {base_sha}...HEAD", out["prompts"]["deep review r2"])
        self.assertIn("over 50; round 2 adds the Opus review.", out["result"]["review"])

    def test_unattributed_revert_hands_back_instead_of_false_clean(self) -> None:
        out = self.run_workflow(
            [[]],
            deep={"1": [{"severity": "P1", "correctness": True, "file": "a.go", "title": "bug", "scenario": "s"}]},
            codex={"2": [{"severity": "P2", "file": "a.go", "title": "regression", "scenario": "s"}]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                    "fixer r2": {"commit": True, "dispositions": [disp("C2.1", "reverted")]}},
        )
        self.assertFalse(out["result"]["ready"], out["result"])
        self.assertIn("without naming a valid fix id", out["result"]["handBack"])
        self.assertIn("Clean head: none yet", out["result"]["review"])


if __name__ == "__main__":
    unittest.main()
