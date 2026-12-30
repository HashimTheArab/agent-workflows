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

from test_models import HOST_JUDGE, PRIMARY, RISKY, fill

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "plugins" / "engineering-workflows" / "workflows" / "converge-pr.js"

# Shell steps for the bot phase and the line count run for real; every other agent returns a scripted answer.
HARNESS = r"""
const fs = require('fs'), path = require('path'), { spawnSync } = require('child_process')
const [wf, scenFile] = process.argv.slice(2)
const S = JSON.parse(fs.readFileSync(scenFile, 'utf8'))
const src = fs.readFileSync(wf, 'utf8').replace(/^export const meta/m, 'const meta')
const run = new (async () => {}).constructor('args', 'agent', 'parallel', 'phase', 'log', src)
let head
const setHead = (h) => fs.writeFileSync(path.join(S.fake, 'head'), head = h) // the PR head the fake gh reports
const calls = [], prompts = {}, agentTypes = {}, models = {}
// With aliases, the step runs as in a user's interactive shell, where any short name may be an alias.
const shell = (cmd) => {
  const r = spawnSync(S.zsh ? 'zsh' : '/bin/bash', ['-c', S.aliases ? `shopt -s expand_aliases\n${S.aliases}\neval "$CMD"` : cmd],
    { encoding: 'utf8', timeout: 60000, env: { ...process.env, PATH: S.path, HOME: S.home, CMD: cmd, WT: S.args.wt, PR_BASE: S.args.base } })
  return { exitCode: r.status, output: ((r.stdout || '') + (r.stderr || '')).slice(-6000) }
}
const git = cmd => shell(`cd ${JSON.stringify(S.args.wt)} && git ${cmd}`).output.trim()
if (!S.resume) git('branch -f work HEAD')
setHead(git('rev-parse work'))
async function agent(prompt, { label, agentType, schema, model }) {
  calls.push(label)
  models[label] = model
  if (agentType) agentTypes[label] = agentType
  prompts[label] = prompt
  if ((S.moves || []).includes(label)) setHead('f'.repeat(40)) // HEAD advances under this step
  if (label === 'codex r1' && S.args.sync) {
    git('-c user.name=t -c user.email=t@t commit -qm sync --allow-empty')
    git('branch -f work HEAD')
    setHead(git('rev-parse work'))
  }
  if (S.rebase === label) git('branch -f base base~1')
  if (S.advance === label) git('branch -f base $(git -c user.name=t -c user.email=t@t commit-tree -p base -m ahead "base^{tree}")')
  if (S.retarget === label) fs.writeFileSync(path.join(S.fake, 'target'), 'other')
  if ((S.nulls || []).includes(label)) return null // an agent that died
  const fx = (S.fixers || {})[label]
  if (label === 'bot fixer' && !schema.properties.dispositions.items.required.includes('correctness')) throw new Error('bot schema permits missing correctness')
  // Shell steps run for real; a Codex review answers through the fake reviewer script with this round's findings.
  if (schema.properties.exitCode) {
    if (label === 'read bots' || label === 'check CI') {
      const commit = (oid, nodes, more) => ({ commit: { oid, statusCheckRollup: { contexts: { ...(more ? { pageInfo: { hasNextPage: true } } : {}), nodes } } } })
      fs.writeFileSync(path.join(S.fake, 'threads.json'), JSON.stringify({ data: { node: { headRefOid: head,
        commits: { nodes: [commit('b'.repeat(40), S.older), commit(head, S.contexts, S.moreContexts)] }, reviewThreads: { nodes: S.threads } } } }))
    }
    const c = label.match(/^codex r(\d)/)
    if (c) {
      const findings = ((S.codex || {})[c[1]] || []).map((f) => ({ correctness: false, ...f })), risk = S.risk || { risky: true, reason: 'changes state' }
      const failOnce = (S.codexFailOnce || []).includes(label) && calls.filter((x) => x === label).length === 1
      fs.writeFileSync(path.join(S.fake, 'codex.json'), JSON.stringify((S.codexFail || []).includes(label) || failOnce ? { exit: 3, err: 'no usable review: secret-dsn' }
        : { head, base: '', since: '', ...(S.codexModel ? { model: S.codexModel } : {}), reviewer: S.reviewer || 'codex', risky: risk.risky, risk: risk.reason, evidence: S.args.done.split('\n').map(() => 'x'.repeat(160)), counted: findings.filter((f) => f.correctness || f.severity !== 'P3').length, findings }))
    }
    if (label.startsWith('publish ') && head === git('rev-parse work')) fs.writeFileSync(path.join(S.fake, 'real'), '')
    const r = shell(prompt.split('\n').slice(2, -2).join('\n'))
    r.output = r.output.trim() // as a relayed command output is
    if (label.startsWith('publish ')) {
      fs.rmSync(path.join(S.fake, 'real'), {force:true})
      const pushed = git('rev-parse work')
      if (!r.exitCode || pushed === git('rev-parse HEAD')) setHead(pushed)
    }
    // The commit the fake PR is at, or the one a scenario says the gate saw before HEAD moved.
    if (S.gatedHead[label]) r.output = r.output.replace(/^GATED=\w+$/m, `GATED=${S.gatedHead[label]}`)
    if ((S.shellReplace || {})[label]) r.output = r.output.replace(S.shellReplace[label][0], S.shellReplace[label][1])
    if ((S.shellSuffix || {})[label]) r.output += S.shellSuffix[label]
    // A model relaying the output may swap two opaque ids.
    if (S.garble && /^read bot/.test(label)) r.output = r.output.replace(/PRRT_[12]\b/g, (x) => x === 'PRRT_1' ? 'PRRT_2' : 'PRRT_1')
    return r
  }
  if (/^deep review r(\d)/.test(label)) return { head: S.deepHead || head, findings: ((S.deep || {})[label.slice(-1)] || []).map((f) => ({ correctness: false, ...f })) }
  if (fx) {
    if (fx.gitlink) git(`update-index --cacheinfo 160000,${fx.gitlink},sub`)
    if (fx.reset) git(`reset --hard ${fx.reset}`)
    if (fx.commit) shell(`cd ${JSON.stringify(S.args.wt)} && seq ${fx.grow || 1} >> ${fx.file || 'a.go'} && git add ${fx.file || 'a.go'} && git -c user.name=t -c user.email=t@t commit -qm ${JSON.stringify(fx.msg || 'grow')}`)
    if (fx.emptyCommit) git('-c user.name=t -c user.email=t@t commit --allow-empty -qm empty')
    return { outcome: fx.outcome || 'done', reason: fx.reason || '', head: fx.head ?? git('rev-parse HEAD'), dispositions: fx.dispositions || [] }
  }
  if (/^closure/.test(label)) {
    const custom = (S.closures || {})[label]
    if (custom) return { head: git('rev-parse HEAD'), ...custom }
    return { head: git('rev-parse HEAD'), preserved: S.preserved, evidence: S.preserved ? ['checked'] : ['original still works', 'the help hint regressed'], results: [...new Set([...prompt.matchAll(/"id":"([^"]+)"/g)].map((m) => m[1]))].map((id) => ({ id, closed: true, reason: 'ok' })) }
  }
  if (/^arbiter/.test(label)) return (S.arbiters || {})[label] ?? S.arbiter ?? { verdict: 'rejection-valid', reason: 'ok' }
  if (/^judge/.test(label)) return S.judge ?? { case_action: 'proceed', verdicts: [...new Set([...prompt.matchAll(/"id":"([^"]+)"/g)].map((m) => m[1]))].map((id) => ({ id, verdict: 'fix', reason: 'ok' })) }
  throw new Error(`unexpected agent ${label}`)
}
const parallel = (fns) => Promise.all(fns.map((f) => f()))
run(S.args, agent, parallel, () => {}, () => {})
  .then((result) => ({ result }), (e) => ({ error: String(e.message || e) }))
  .then((out) => console.log(JSON.stringify({ ...out, calls, prompts, agentTypes, models })))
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
  "pr view") target=$(cat "$FAKE/target" 2>/dev/null || echo "${PR_BASE:-main}")
    case "$*" in
    *url*) cat "$FAKE/url" 2>/dev/null || echo https://github.com/o/r/pull/1 ;;
    *headRefName*) echo work ;;
    *isCrossRepository*) if [ -f "$FAKE/fork" ]; then echo true; else echo false; fi ;;
    *headRepository*) echo REPO_ID ;;
    *headRefOid*) if [ -f "$FAKE/real" ] && [ ! -f "$FAKE/lag" ]; then h=$(git -C "$WT" rev-parse work); else h=$(cat "$FAKE/head"); fi
                  case "$*" in
                    *baseRefOid*) echo "$h $target $(git -C "$(cat "$FAKE/fork" 2>/dev/null || echo "$WT")" rev-parse "$target")" ;;
                    *baseRefName*) echo "$h $target" ;;
                    *) echo "$h" ;; esac ;;
    *baseRefName*) echo "$target" ;;
    *baseRefOid*) git -C "$WT" rev-parse "$target" ;;
    *body*) n=$(( $(cat "$FAKE/views" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/views"
            [ "$n" != "$(cat "$FAKE/view.fail" 2>/dev/null)" ] || exit 1; cat "$FAKE/body.md" 2>/dev/null || : ;;
    *) echo PR_ID ;; esac ;;
  "repo view") echo "GraphQL: API rate limit already exceeded" >&2; exit 4 ;;
  "pr edit") [ ! -f "$FAKE/edit.fail" ] || exit 1; cp "$5" "$FAKE/body.md"
             [ ! -f "$FAKE/edit.moves" ] || { rm "$FAKE/edit.moves"; echo eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee > "$FAKE/head"; cp "$FAKE/newer" "$FAKE/body.md"; } ;;
  "api -X") [ ! -f "$FAKE/edit.fail" ] || exit 1; jq -j .body > "$FAKE/body.md"
            [ ! -f "$FAKE/edit.moves" ] || { rm "$FAKE/edit.moves"; echo eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee > "$FAKE/head"; cp "$FAKE/newer" "$FAKE/body.md"; }
            date -u +%Y-%m-%dT%H:%M:%SZ ;;
  "api -i") if [ -f "$FAKE/etag.sh" ]; then sh "$FAKE/etag.sh" "$@"; fi ;;
  "api repos/"*/compare/*) range="${2##*/compare/}"; range="${range%%[?]*}"
    git -C "$WT" merge-base "$(git -C "$(cat "$FAKE/fork" 2>/dev/null || echo "$WT")" rev-parse "${range%%...*}")" "${range##*...}" 2>/dev/null || echo unrelated ;;
  "api repos/"*/pulls/*) [ ! -f "$FAKE/gh.hint" ] || cat "$FAKE/gh.hint" >&2
    target=$(cat "$FAKE/target" 2>/dev/null || echo "${PR_BASE:-main}")
    if [ -f "$FAKE/real" ] && [ ! -f "$FAKE/lag" ]; then h=$(git -C "$WT" rev-parse work); else h=$(cat "$FAKE/head"); fi
    [ ! -f "$FAKE/prhead" ] || h=$(cat "$FAKE/prhead")
    f=""; prev=""; for a in "$@"; do [ "$prev" != "--jq" ] || f="$a"; prev="$a"; done
    case "$f" in *join*) bdir=$(cat "$FAKE/fork" 2>/dev/null || echo "$WT") ;; *) bdir="$WT" ;; esac
    case "$f" in ""|*body*) n=$(( $(cat "$FAKE/views" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/views"
            [ "$n" != "$(cat "$FAKE/view.fail" 2>/dev/null)" ] || exit 1 ;; esac
    if [ -f "$FAKE/fork" ]; then hr=fork/r; else hr=o/r; fi
    jq -n --arg url "$(cat "$FAKE/url" 2>/dev/null || echo https://github.com/o/r/pull/1)" --arg h "$h" --arg t "$target" \\
      --arg b "$(git -C "$bdir" rev-parse "$target")" --arg hr "$hr" --arg body "$(cat "$FAKE/body.md" 2>/dev/null)" \\
      '{html_url: $url, node_id: "PR_ID", body: $body, base: {ref: $t, sha: $b, repo: {full_name: "o/r"}},
        head: {ref: "work", sha: $h, repo: {full_name: $hr, node_id: "REPO_ID"}}}' |
      if [ -n "$f" ]; then jq -r "$f"; else cat; fi ;;
  "api repos/"*) jq -n --arg d "$(cat "$FAKE/default" 2>/dev/null || echo main)" '{node_id: "REPO_ID", default_branch: $d}' ;;
  "auth git-credential") cat > /dev/null; echo username=x-access-token; echo password=GHTOKEN ;;
  "api graphql") case "$*" in
    *mutation*) echo "$*" >> "$FAKE/mutations.log"; echo '{}' ;;
    *) n=$(( $(cat "$FAKE/n" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/n"
       if [ -f "$FAKE/retarget.after.ops" ]; then rm "$FAKE/retarget.after.ops"; echo other > "$FAKE/target"; fi
       if [ -f "$FAKE/real" ]; then jq --arg h "$(git -C "$WT" rev-parse work)" '.data.node.headRefOid = $h | .data.node.commits.nodes[-1].commit.oid = $h | [.]' "$FAKE/threads.json"; exit; fi
       q="$FAKE/q$n.json"; [ -f "$q" ] || q="$FAKE/threads.json"; [ -s "$q" ] || exit 1
       case "$*" in *--paginate*--slurp*'$endCursor'*pageInfo*) jq -s . "$q" ;; *) jq -c -n input "$q" ;; esac ;;
  esac ;;
esac
"""
CODERABBIT = {"__typename": "StatusContext", "context": "CodeRabbit", "state": "SUCCESS",
              "description": "Review completed", "creator": {"login": "coderabbitai"}}


# Git over SSH: -G names an alias's real host; any other call serves the repository in $FAKE/origin, or the worktree.
SSH = r"""#!/bin/bash
last="${!#}"
if [ "$1" = -G ]; then echo "hostname $(cat "$FAKE/ssh.$last" 2>/dev/null || echo "$last")"; exit; fi
cmd="${last%% *}"
exec git "${cmd#git-}" "$(cat "$FAKE/origin" 2>/dev/null || echo "$WT")"
"""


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
        (self.bin / "ssh").write_text(SSH)
        (self.bin / "ssh").chmod(0o755)
        (self.bin / "codex").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "codex").chmod(0o755)
        self.home = self.tmp / "home"
        reviewer = self.home / ".claude/plugins/marketplaces/hashim-workflows/scripts/codex-review.js"
        reviewer.parent.mkdir(parents=True)
        reviewer.write_text(REVIEWER)
        shutil.copy(ROOT / "scripts/converge-ops.js", reviewer.parent)
        shutil.copy(ROOT / "scripts/t3-delegate.js", reviewer.parent)
        shutil.copy(ROOT / "models.json", reviewer.parent.parent)
        self.wt = self.tmp / "wt"
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.wt)], check=True, env=env)
        for cmd in (["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
                    ["checkout", "-qb", "candidate"],
                    ["remote", "add", "origin", "git@github.com:o/r.git"],
                    ["config", "core.sshCommand", f"FAKE={self.fake} WT={self.wt} {self.bin}/ssh"],
                    ["config", "ssh.variant", "ssh"],
                    ["config", f"url.{self.wt}.insteadOf", "https://github.com/o/r"]):  # the PR's base repository
            subprocess.run(["git", "-C", str(self.wt), *cmd], check=True, env=env)

    def head(self, ref="HEAD") -> str:
        return subprocess.check_output(["git", "-C", self.wt, "rev-parse", ref], text=True).strip()

    def polls(self) -> int:
        return int((self.fake / "n").read_text())

    def snapshot(self, threads: list, contexts: list, older: list | None = None) -> str:
        commit = lambda oid, nodes: {"commit": {"oid": oid, "statusCheckRollup": {"contexts": {"nodes": nodes}}}}
        return json.dumps({"data": {"node": {"headRefOid": self.head(), "commits": {"nodes": [
            commit("b" * 40, older or []), commit(self.head(), contexts)]}, "reviewThreads": {"nodes": threads}}}})

    def reviews(self) -> list[str]:
        """The arguments of each Codex review run."""
        log = self.fake / "codex.log"
        return log.read_text().splitlines() if log.exists() else []

    def mutations(self) -> list[str]:
        log = self.fake / "mutations.log"
        return log.read_text().splitlines() if log.exists() else []

    def run_workflow(self, threads: list, fixers: dict | None = None, deep: dict | None = None,
                     path: str | None = None, garble: bool = False, codex: dict | None = None,
                     contexts: list | None = None, older: list | None = None, preserved: bool = True,
                     nulls: list | None = None, moves: list | None = None, body: str = "", risk: dict | None = None,
                     codex_fail: list | None = None, codex_fail_once: list | None = None, closures: dict | None = None,
                     arbiters: dict | None = None, gated_head: dict | None = None, retarget: str = "", rebase: str = "", advance: str = "", aliases: str = "", zsh: bool = False, reviewer: str = "Codex", arbiter: dict | None = None, judge: dict | None = None, more_contexts: bool = False, deep_head: str = "", allowed: str = "", env_profile: str = "", shell_suffix: dict | None = None, shell_replace: dict | None = None, **args) -> dict:
        (self.fake / "body.md").write_text(body)
        (self.fake / "views").unlink(missing_ok=True)
        deep_opt = args.pop("deepReview", bool(deep))
        wf_args = {"wt": str(self.wt), "base": "main", "pr": "1", "gate": "true", "done": "x", **args}
        if deep_opt is not None:
            wf_args["deep"] = deep_opt
        scen = {
            "args": wf_args,
            "threads": threads[0] if threads else [], "fixers": fixers or {}, "deep": deep or {}, "fake": str(self.fake), "garble": garble,
            "codex": codex or {}, "contexts": [CODERABBIT] if contexts is None else contexts, "moreContexts": more_contexts,
            "older": older or [], "preserved": preserved, "resume": "Resume: " in body, "nulls": nulls or [], "moves": moves or [], "risk": risk,
            "retarget": retarget, "rebase": rebase, "advance": advance, "codexFail": codex_fail or [], "codexFailOnce": codex_fail_once or [], "closures": closures or {}, "arbiters": arbiters or {}, "gatedHead": gated_head or {}, "reviewer": reviewer, "arbiter": arbiter, "judge": judge, "aliases": aliases, "zsh": zsh, "deepHead": deep_head, "home": str(self.home), "shellSuffix": shell_suffix or {}, "shellReplace": shell_replace or {},
            "path": path or f"{self.bin}{os.pathsep}{os.environ['PATH']}",
        }
        (self.tmp / "scen.json").write_text(json.dumps(scen))
        (self.tmp / "harness.cjs").write_text(HARNESS)
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        out = subprocess.run(["node", str(self.tmp / "harness.cjs"), str(WORKFLOW), str(self.tmp / "scen.json")],
                             check=True, capture_output=True, text=True,
                             env={**base_env, "FAKE": str(self.fake), "GIT_CONFIG_GLOBAL": "/dev/null",
                                  "GIT_TERMINAL_PROMPT": "0",
                                  **({"AGENT_WORKFLOWS_ALLOWED_MODELS": allowed} if allowed else {}),
                                  **({"AGENT_WORKFLOWS_PROFILE": env_profile} if env_profile else {})})
        return json.loads(out.stdout)

    def test_codex_host_runs_the_workflow_with_sol_and_astra(self) -> None:
        codex = self.bin / "codex"
        codex.write_text(fill(r"""#!/usr/bin/env python3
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

model = arg("-m")
schema = json.loads(Path(arg("--output-schema")).read_text())
check_schema(schema)
props = schema["properties"]
assert "exitCode" not in props, "shell steps should run directly in Node, not via codex exec"
if "risky" in props:
    assert model == "@PRIMARY.id@" and arg("-c") == 'model_reasoning_effort="@PRIMARY.effort@"'
    assert arg("--sandbox") == "read-only"
    head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
    role = "review"
    answer = dict(head=head, risky=True, risk="state", design_verdict="keep", design_reason="ok", evidence=["checked"], findings=[])
else:
    prompt = sys.stdin.read()
    assert "240000 ms" not in prompt, "Claude-specific wait rule leaked to Codex host"
    assert "original outcome" in prompt
    if "case_action" in props:
        assert model == "@HOST_JUDGE.id@" and arg("-c") == 'model_reasoning_effort="@HOST_JUDGE.effort@"'
        role = "judge"
        assert arg("--sandbox") == "read-only"
        ids = list(dict.fromkeys(re.findall(r'"id":"([^"]+)"', prompt)))
        answer = dict(case_action="proceed", verdicts=[dict(id=i, verdict="fix", reason="ok") for i in ids])
    elif "dispositions" in props:
        assert model == "@HOST_JUDGE.id@" and arg("-c") == 'model_reasoning_effort="@HOST_JUDGE.effort@"'
        role = "fixer"
        assert arg("--sandbox") == "danger-full-access"
        wt = Path(arg("-C"))
        (wt / "a.go").write_text("fixed\n")
        subprocess.run(["git", "-C", str(wt), "add", "a.go"], check=True)
        subprocess.run(["git", "-C", str(wt), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "fix"], check=True)
        head = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()
        answer = dict(outcome="done", reason="ok", head=head, dispositions=[
            dict(id="D1.1", correctness=True, action="rejected", reason="not real", test="", causedBy=""),
            dict(id="D1.2", correctness=False, action="fixed", reason="fixed", test="t", causedBy=""),
        ])
    elif "findings" in props:
        assert model == "@HOST_JUDGE.id@" and arg("-c") == 'model_reasoning_effort="@HOST_JUDGE.effort@"'
        role = "deep"
        assert arg("--sandbox") == "read-only"
        first = not Path(os.environ["FAKE"], "deep-seen").exists()
        Path(os.environ["FAKE"], "deep-seen").write_text("1")
        head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
        answer = dict(head=head, design_verdict="keep", design_reason="ok", findings=[
            dict(correctness=True, severity="P1", file="a.go", line=1, title="disputed", scenario="s", origin="introduced", faults=0, evidence_rung=3, contradicts_non_goal=False, adds="fix"),
            dict(correctness=True, severity="P1", file="a.go", line=2, title="fixme", scenario="s", origin="introduced", faults=0, evidence_rung=3, contradicts_non_goal=False, adds="fix"),
        ] if first else [])
    elif "results" in props:
        assert model == "@HOST_JUDGE.id@" and arg("-c") == 'model_reasoning_effort="@HOST_JUDGE.effort@"'
        role = "closure"
        assert arg("--sandbox") == "danger-full-access"
        ids = list(dict.fromkeys(re.findall(r'"id":"([^"]+)"', prompt)))
        head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
        answer = dict(head=head, preserved=True, evidence=["checked"], results=[dict(id=i, closed=True, reason="ok") for i in ids])
    elif "verdict" in props:
        assert model == "@HOST_JUDGE.id@" and arg("-c") == 'model_reasoning_effort="@HOST_JUDGE.effort@"'
        role = "arbiter"
        assert arg("--sandbox") == "read-only"
        flag = Path(os.environ["FAKE"], "arbiter-limited")
        if not flag.exists():
            flag.write_text("1")
            print("ERROR: HTTP 429 rate limit exceeded; retry-after 1s", file=sys.stderr)
            sys.exit(1)
        answer = dict(verdict="rejection-valid", reason="confirmed")
    else:
        raise AssertionError(f"unexpected schema: {props}")
with Path(os.environ["FAKE"], "roles").open("a") as log:
    print(role, file=log)
Path(arg("-o")).write_text(json.dumps(answer))
"""))
        codex.chmod(0o755)
        claude = self.bin / "claude"
        claude.write_text("#!/bin/sh\necho 'claude should not run when Sol succeeds' >&2\nexit 1\n")
        claude.chmod(0o755)
        subprocess.run(["git", "-C", self.wt, "branch", "work"], check=True)
        (self.fake / "real").touch()
        subprocess.run(["git", "-C", self.wt, "fetch", "origin"], check=True, capture_output=True)
        subprocess.run(["git", "-C", self.wt, "branch", "-u", "origin/main"], check=True, capture_output=True)
        head = subprocess.check_output(["git", "-C", self.wt, "rev-parse", "HEAD"], text=True).strip()
        (self.fake / "head").write_text(head)
        (self.fake / "threads.json").write_text(self.snapshot([], []))
        args = dict(wt=str(self.wt), base="main", pr=1, gate="true", done="original outcome", deep=True)
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        env = {**base_env, "WT": str(self.wt), "FAKE": str(self.fake), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "HOME": str(self.home), "GIT_CONFIG_GLOBAL": "/dev/null"}
        env["AGENT_WORKFLOWS_BIN"] = str(self.bin)
        subprocess.run([ROOT / "install.sh"], env=env, check=True, capture_output=True)
        run = subprocess.run(["converge-pr"], input=json.dumps(args), text=True,
                             env=env, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        self.assertEqual(set((self.fake / "roles").read_text().splitlines()), {"review", "deep", "judge", "fixer", "closure", "arbiter"})
        self.assertTrue(json.loads(run.stdout)["ready"])
        final_head = subprocess.check_output(["git", "-C", self.wt, "rev-parse", "HEAD"], text=True).strip()
        body = (self.fake / "body.md").read_text()
        self.assertIn(f"{HOST_JUDGE['id']} 2", body)
        self.assertIn(f"Clean head: {final_head} from {self.head('main')}", body)
        self.assertIn(f"Codex ({PRIMARY['id']}, {PRIMARY['effort']}) 0", body)

        (self.bin / "gh").write_text("#!/bin/sh\necho 'network denied' >&2\nexit 1\n")
        denied = subprocess.run(["node", ROOT / "scripts/converge-pr.js"], input=json.dumps(args), text=True,
                                env=env, capture_output=True)
        self.assertEqual(denied.returncode, 1)
        self.assertIn("network denied", json.loads(denied.stdout)["handBack"])
        self.assertIn("standalone codex exec", denied.stderr)
        self.assertEqual((self.fake / "body.md").read_text(), body)

    def test_codex_host_sigterm_kills_active_codex_child_and_cleans_tmpdir(self) -> None:
        codex = self.bin / "codex"
        codex.write_text(fill(r"""#!/usr/bin/env python3
import json, os, signal, subprocess, sys
from pathlib import Path
def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]
if arg("-m") == "@PRIMARY.id@":
    head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
    Path(arg("-o")).write_text(json.dumps({"head": head, "risky": False, "risk": "none", "evidence": ["checked"], "findings": []}))
    sys.exit(0)
spec = Path(arg("--output-schema"))
tmp = Path(os.environ["FAKE"], "codex.started.tmp")
tmp.write_text(json.dumps({"pid": os.getpid(), "dir": str(spec.parent)}))
os.replace(tmp, Path(os.environ["FAKE"], "codex.started"))
signal.pause()
"""))
        codex.chmod(0o755)
        subprocess.run(["git", "-C", self.wt, "fetch", "origin"], check=True, capture_output=True)
        subprocess.run(["git", "-C", self.wt, "branch", "-u", "origin/main"], check=True, capture_output=True)
        head = subprocess.check_output(["git", "-C", self.wt, "rev-parse", "HEAD"], text=True).strip()
        (self.fake / "head").write_text(head)
        (self.fake / "threads.json").write_text(self.snapshot([], []))
        args = dict(wt=str(self.wt), base="main", pr=1, gate="true", done="x", deep=True)
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        env = {**base_env, "FAKE": str(self.fake), "PATH": f"{self.bin}:{os.environ['PATH']}",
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
        draft = self.head()
        bug = {"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}
        out = self.run_workflow(
            [[]], deep={"1": [bug, {**bug, "title": "other"}]}, arbiter={},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]}},
        )
        self.assertIn("closure r1", out["calls"])
        self.assertIn("arbiter D1.2", out["calls"])
        self.assertIn("invalid verdict", out["result"]["handBack"])
        self.assertNotEqual(self.head(), draft)
        self.assertEqual(self.head("work"), draft)
        self.assertNotIn("Outcome 1 at " + self.head()[:12], out["result"]["review"])
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(out["result"]["fixed"], [])
        self.assertEqual([f["id"] for f in out["result"]["open"]], ["D1.1", "D1.2"])

    def test_upheld_dispute_keeps_the_unpublished_fix_open(self) -> None:
        draft = self.head()
        bug = {"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}
        fx_disp = [disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]
        out = self.run_workflow(
            [[]], deep={"1": [bug, {**bug, "title": "other"}]}, arbiter={"verdict": "finding-stands", "reason": "still fails"},
            fixers={"fixer r1": {"commit": True, "dispositions": fx_disp},
                    "fixer r1 repair": {"commit": True, "dispositions": fx_disp}},
        )
        self.assertIn("closure r1", out["calls"])
        self.assertIn("arbiter D1.2", out["calls"])
        self.assertIn("closure r1 repair", out["calls"])
        self.assertIn("arbiter D1.2 repair", out["calls"])
        self.assertEqual(self.head("work"), draft)
        self.assertEqual(out["result"]["fixed"], [])
        self.assertEqual({f["id"] for f in out["result"]["open"]}, {"D1.1", "D1.2"})
        handoff = out["result"]["handoff"]
        self.assertIn(f"Local unpushed candidate: `{self.head()}` (not published to the PR).", handoff)
        self.assertNotIn("Published round 1 fixes:", handoff)
        self.assertIn("| D1.1 P1 bug (a.go) | Open | Workflow evidence: Verified locally, not published", handoff)
        self.assertIn("| D1.2 P1 other (a.go) | Open | Workflow evidence: Arbiter: still fails |", handoff)

    def test_unpublished_revert_keeps_the_published_fix_and_the_bot_thread(self) -> None:
        out = self.run_workflow(
            [[thread(1, "**Regression**"), thread(2, "_Major_\n\n**Other**")]], replyBots=True,
            deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                    "bot fixer": {"commit": True, "dispositions": [disp("B1", "reverted", causedBy="D1.1"),
                                                                  disp("B2", "rejected", correctness=True)]}},
            arbiter={"verdict": "finding-stands", "reason": "still fails"},
        )
        r = out["result"]
        self.assertIn("closure rbots", out["calls"])
        self.assertIn("arbiter B2", out["calls"])
        self.assertFalse(r["ready"])
        self.assertEqual(self.head("work"), self.head("HEAD~1"))
        self.assertEqual(r["reviewedHead"], self.head("work"))
        self.assertTrue(any(f.startswith("D1.1 ") for f in r["fixed"]))
        self.assertEqual({f["id"] for f in r["open"]}, {"B1", "B2"})
        self.assertIn("Local revert for B1 reopens D1.1", r["review"])
        self.assertEqual(self.mutations(), [])
        handoff = r["handoff"]
        self.assertIn(f"Published round 1 fixes: `{self.head('HEAD~1')}` (verified by closure r1).", handoff)
        self.assertIn(f"Local unpushed candidate: `{self.head()}` (not published to the PR).", handoff)
        self.assertIn("| D1.1 P1 bug (a.go) | Fixed | Workflow evidence:", handoff)
        self.assertIn("| B1 P2 Regression (a.go:11) | Open | Workflow evidence: Local revert verified", handoff)
        self.assertIn("| B2 P1 [correctness] Other (a.go:12) | Open | Workflow evidence: Arbiter: still fails |", handoff)

    def test_bot_revert_reopens_the_review_fix_it_undoes(self) -> None:
        out = self.run_workflow(
            [[thread(1, "**Undo this**")]],
            deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                    "bot fixer": {"commit": True, "dispositions": [disp("B1", "reverted", causedBy="D1.1")]}},
        )
        r = out["result"]
        self.assertFalse(r["ready"])
        self.assertIn("Local revert for B1 reopens D1.1", r["review"])
        self.assertNotIn("publish bots", out["calls"])
        self.assertEqual([f["id"] for f in r["open"]], ["B1"])
        self.assertTrue(any(f.startswith("D1.1") for f in r["fixed"]))

    def test_p2_and_p3_correctness_findings_are_advisory_and_do_not_block_convergence(self) -> None:
        p2 = {"severity": "P2", "correctness": True, "file": "a.go", "line": 4, "title": "edge case", "scenario": "s"}
        p3 = {"severity": "P3", "correctness": True, "file": "a.go", "line": 9, "title": "loss", "scenario": "s"}
        out = self.run_workflow([[]], codex={"1": [p2]}, deep={"1": [p3]})
        r = out["result"]
        self.assertTrue(r["ready"], r)
        self.assertNotIn("fixer r1", out["calls"])
        self.assertEqual([c for c in out["calls"] if c.startswith("arbiter")], [])
        self.assertEqual(r["open"], [])
        self.assertEqual(len(r["followUps"]), 2)
        self.assertIn("C1.1 P2 a.go:4: [correctness] edge case", r["followUps"])
        self.assertIn("D1.1 P3 a.go:9: [correctness] loss", r["followUps"])
        self.assertIn("| C1.1 P2 [correctness] edge case (a.go:4) | Follow-up | Workflow evidence: Advisory finding; not required to fix. |", r["handoff"])
        self.assertIn(f"Clean head: {self.head()} from {self.head('main')}", r["review"])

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

    def test_p2_and_p3_bot_threads_with_correctness_do_not_block_or_arbitrate(self) -> None:
        out = self.run_workflow([[thread(1, "_🧹 Nitpick_\n\n**Lost write**"), thread(2, "**Advisory bug**")]],
                                replyBots=True,
                                fixers={"bot fixer": {"dispositions": [
                                    disp("B1", "follow-up", correctness=True),
                                    disp("B2", "rejected", correctness=True),
                                ]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual([c for c in out["calls"] if c.startswith("arbiter")], [])
        self.assertEqual(len(self.mutations()), 2)

        # Returning blocked on advisory-only P2/P3 bot threads with a clean worktree does not stall convergence
        # and does not post unverified replies.
        blocked_adv = self.run_workflow(
            [[thread(1, "**Advisory product question**")]], replyBots=True,
            fixers={"bot fixer": {"outcome": "blocked", "reason": "needs product input"}},
        )
        self.assertTrue(blocked_adv["result"]["ready"], blocked_adv["result"])
        self.assertEqual(blocked_adv["result"]["open"], [])
        self.assertEqual(len(self.mutations()), 2)  # no new replies posted when bot fixer returned blocked
        self.assertTrue(any("needs product input" in f for f in blocked_adv["result"]["followUps"]))
        self.assertIn("bot fixer blocked on advisory thread", blocked_adv["result"]["bots"][0])

        # If bot fixer mutated the checkout before returning blocked, fail closed.
        blocked_dirty = self.run_workflow(
            [[thread(1, "**Advisory product question**")]], replyBots=True,
            fixers={"bot fixer": {"commit": True, "outcome": "blocked", "reason": "partial edit"}},
        )
        self.assertFalse(blocked_dirty["result"]["ready"])
        self.assertIn("bot fixer blocked: partial edit", blocked_dirty["result"]["handBack"])
        subprocess.run(["git", "-C", self.wt, "reset", "-q", "--hard", "HEAD~1"], check=True)

        # A P1 bot thread returning blocked still hands back.
        blocked_p1 = self.run_workflow(
            [[thread(1, "_Major_\n\n**Blocking defect**")]], replyBots=True,
            fixers={"bot fixer": {"outcome": "blocked", "reason": "out of scope"}},
        )
        self.assertFalse(blocked_p1["result"]["ready"])
        self.assertIn("bot fixer blocked: out of scope", blocked_p1["result"]["handBack"])

        # Advisory bot fix fails gate on attempt 1, repair resets to baseline and returns blocked (empty head):
        # stale candidate is cleared and a post-CI-failure checkpoint resumes cleanly.
        draft = self.head()
        gate_cmd = 'test "$(git log -1 --format=%s)" != bad-bot-fix'
        fail_ci = {"__typename": "CheckRun", "id": "F1", "name": "ci", "status": "COMPLETED",
                   "conclusion": "FAILURE", "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
        pass_ci = {**fail_ci, "conclusion": "SUCCESS"}
        gate_blocked = self.run_workflow(
            [[thread(1, "**Advisory refactor**")]], gate=gate_cmd, contexts=[CODERABBIT, fail_ci],
            fixers={
                "bot fixer": {"commit": True, "msg": "bad-bot-fix", "dispositions": [disp("B1", "fixed", test="t")]},
                "bot fixer repair": {"reset": draft, "outcome": "blocked", "reason": "reverted advisory attempt", "head": ""},
            },
        )
        self.assertFalse(gate_blocked["result"]["ready"])
        self.assertNotIn("Local unpushed candidate:", gate_blocked["result"]["handoff"])
        self.assertTrue(gate_blocked["result"]["resume"])
        resumed_ok = self.run_workflow(
            [[thread(1, "**Advisory refactor**")]], gate=gate_cmd, contexts=[CODERABBIT, pass_ci],
            body=(self.fake / "body.md").read_text(),
        )
        self.assertTrue(resumed_ok["result"]["ready"], resumed_ok["result"])
        self.assertNotIn("Local unpushed candidate:", resumed_ok["result"]["handoff"])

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

    def test_bot_fix_head_is_the_clean_head(self) -> None:
        out = self.run_workflow([[thread(1, "**A**"), thread(2, "_🧹 Nitpick_\n\n**Rename y**")]],
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t"),
                                                                                    disp("B2", "follow-up")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertTrue(any("Rename y" in f for f in out["result"]["followUps"]))
        # The record names the head the bot fix moved to, which the closure check verified.
        self.assertIn("Clean head: " + self.head() + " from ", (self.fake / "body.md").read_text())
        # The bots were read before that fix, so the report claims nothing about them on it.
        self.assertEqual(out["result"]["bots"][-1], "Not read on " + self.head() + ": the bot fix came after the bot read")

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
        handoff = out["result"]["handoff"]
        self.assertTrue(handoff.startswith("**Independent reviewer status**"))
        self.assertIn("No independent review completed in this run.", handoff)
        self.assertIn("No findings recorded.", handoff)
        self.assertIn("failed: fetch base failed", handoff)

    def test_interrupted_closure_resumes_only_the_missing_work(self) -> None:
        self.size_repo()
        draft = self.head()
        out = self.run_workflow([[]], base="base", nulls=["closure r1"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "private-trigger'🚀" * 10000}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        body = (self.fake / "body.md").read_text()
        self.assertIn("Resume: ", body)
        self.assertNotIn("private-trigger", body)
        self.assertIn("Clean head: none yet", body)
        self.assertEqual(self.head("work"), draft)
        self.assertNotEqual(self.head(), draft)
        stale = self.run_workflow([[]], base="base", body=body, done="new behavior", deepReview=True)
        self.assertFalse(stale["result"]["ready"])
        self.assertEqual(self.head("work"), draft)
        resumed = self.run_workflow([[]], base="base", body=body, deepReview=True)
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertEqual(self.head("work"), self.head())
        self.assertIn("closure r1", resumed["calls"])
        self.assertNotIn("fixer r1", resumed["calls"])
        self.assertNotIn("codex r1", resumed["calls"])
        self.assertNotIn("Resume: ", (self.fake / "body.md").read_text())

    def test_model_lock_refuses_an_unlocked_checkpoint(self) -> None:
        self.size_repo()
        (self.bin / "claude").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "claude").chmod(0o755)
        out = self.run_workflow([[]], base="base", nulls=["deep review r1"], deepReview=True)
        self.assertTrue(out["result"]["resume"])
        body = (self.fake / "body.md").read_text()
        locked = self.run_workflow([[]], base="base", body=body, deepReview=True, allowed="opus")
        self.assertFalse(locked["result"]["ready"], locked["result"])
        self.assertIn("same worktree, head, base", locked["result"]["handBack"])
        self.assertNotIn("deep review r1", locked["calls"])
        locked_arg = self.run_workflow([[]], base="base", body=body, deepReview=True, models=["opus"])
        self.assertFalse(locked_arg["result"]["ready"], locked_arg["result"])
        self.assertIn("same worktree, head, base", locked_arg["result"]["handBack"])
        unlocked = self.run_workflow([[]], base="base", body=body, deepReview=True)
        self.assertTrue(unlocked["result"]["ready"], unlocked["result"])
        self.assertNotIn("codex r1", unlocked["calls"])

    def test_retarget_during_interruption_blocks_resume(self) -> None:
        self.size_repo()
        draft = self.head()
        out = self.run_workflow([[]], base="base", nulls=["closure r1"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertTrue(out["result"]["resume"])
        (self.fake / "target").write_text("main")
        resumed = self.run_workflow([[]], base="base", body=(self.fake / "body.md").read_text(), deepReview=True)
        self.assertFalse(resumed["result"]["ready"])
        self.assertNotIn("closure r1", resumed["calls"])
        self.assertEqual(self.head("work"), draft)

    def test_changed_base_commit_invalidates_interrupted_review(self) -> None:
        self.size_repo()
        out = self.run_workflow([[]], base="base", nulls=["deep review r1"], deepReview=True)
        self.assertTrue(out["result"]["resume"])
        self.git("branch", "-f", "base", "HEAD")
        resumed = self.run_workflow([[]], base="base", body=(self.fake / "body.md").read_text(), deepReview=True)
        self.assertIn("same worktree, head, base", resumed["result"]["handBack"])
        self.assertNotIn("deep review r1", resumed["calls"])

    def test_a_base_that_moves_ahead_keeps_the_review(self) -> None:
        finding = {"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]}
        fix = {"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}}
        self.size_repo()
        for step in ("publish 1", "read bots", "write PR body"):
            with self.subTest(step=step):
                out = self.run_workflow([[]], base="base", advance=step, deep=finding, fixers=fix)
                self.assertTrue(out["result"]["ready"], out["result"])
                self.assertEqual(self.head("work"), self.head())
        out = self.run_workflow([[]], base="base", nulls=["closure r1"], deep=finding, fixers=fix)
        self.assertTrue(out["result"]["resume"])
        resumed = self.run_workflow([[]], base="base", advance="fetch base", deepReview=True, body=(self.fake / "body.md").read_text())
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("codex r1", resumed["calls"])
        self.assertEqual(self.head("work"), self.head())

    def test_a_pinned_base_whose_target_moves_ahead_resumes(self) -> None:
        self.size_repo()
        (self.fake / "target").write_text("base")
        other = self.head("base~1")
        for base in ("FETCH_HEAD", self.head("base")):
            with self.subTest(base=base):
                self.git("fetch", "-q", str(self.wt), "base")
                out = self.run_workflow([[]], base=base, nulls=["closure r1"],
                                        deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                        fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
                self.assertTrue(out["result"]["resume"], out["result"])
                body = (self.fake / "body.md").read_text()
                resumed = self.run_workflow([[]], base=base, advance="fetch base", deepReview=True, body=body)
                self.assertTrue(resumed["result"]["ready"], resumed["result"])
                self.assertNotIn("codex r1", resumed["calls"])
        wrong = self.run_workflow([[]], base=other)
        self.assertIn("could not confirm base", wrong["result"]["handBack"])

    def test_a_checkpoint_with_spaces_at_page_edges_resumes(self) -> None:
        self.size_repo()
        out = self.run_workflow([[]], base="base", nulls=["closure r1"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "a" + " " * 20000 + "b"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertTrue(out["result"]["resume"])
        resumed = self.run_workflow([[]], base="base", deepReview=True, body=(self.fake / "body.md").read_text())
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("fixer r1", resumed["calls"])

    def test_edited_bot_evidence_invalidates_saved_disposition(self) -> None:
        self.size_repo()
        prefix = "_Major_ **Repro**\n" + "x" * 300
        out = self.run_workflow([[thread(1, prefix + "first")]], base="base", replyBots=True, nulls=["arbiter B1"],
                                fixers={"bot fixer": {"dispositions": [disp("B1", "rejected", correctness=True)]}})
        self.assertTrue(out["result"]["resume"])
        resumed = self.run_workflow([[thread(1, prefix + "changed")]], base="base", replyBots=True,
                                    body=(self.fake / "body.md").read_text())
        self.assertIn("bot threads changed", resumed["result"].get("handBack", ""))
        self.assertNotIn("arbiter B1", resumed["calls"])
        self.assertEqual(self.mutations(), [])

    def test_a_failed_gate_hands_back_before_any_round(self) -> None:
        logs = []
        for code in (2, 75):
            gate = f"printf '%09000d' 1; echo secret-dsn; exit {code}"
            r = self.run_workflow([[]], gate=gate)["result"]
            self.assertEqual(r["roundsUsed"], 0)
            self.assertIn(f"codex r1 failed (exit {code}): gate failed", r["handBack"])
            failure = r["failure"]
            self.assertEqual(failure["exitCode"], code)
            self.assertIn("secret-dsn", failure["diagnostic"])
            self.assertLess(len(failure["diagnostic"]), 2000)
            logs.append(Path(failure["logPath"]))
            self.assertIn(str(logs[-1]), r["handBack"])
            self.assertNotIn(str(logs[-1]), (self.fake / "body.md").read_text())
            self.assertNotIn("secret-dsn", (self.fake / "body.md").read_text())
        self.assertEqual(len(set(logs)), 2)
        for log in logs:
            self.assertGreater(log.stat().st_size, 9000)
            self.assertEqual(log.stat().st_mode & 0o077, 0)
        self.assertEqual(self.reviews(), [])
        # A passing gate removes its temporary log file instead of leaving logs behind in .git/.
        git_dir = Path(subprocess.check_output(["git", "-C", str(self.wt), "rev-parse", "--absolute-git-dir"], text=True).strip())
        before_logs = set(git_dir.glob("converge-gate-*.log"))
        ok = self.run_workflow([[]], gate="echo pass-output")["result"]
        self.assertTrue(ok["ready"], ok)
        self.assertEqual(set(git_dir.glob("converge-gate-*.log")), before_logs)

    def test_converge_ops_record_handles_missing_or_empty_rr_ids_file(self) -> None:
        ops = Path(__file__).resolve().parent / "converge-ops.js"
        git_dir = Path(subprocess.check_output(["git", "-C", str(self.wt), "rev-parse", "--absolute-git-dir"], text=True).strip())
        ids_file = git_dir / "converge-rr-ids.json"
        rr_pass = {"__typename": "CheckRun", "id": "RR_NEW", "name": "Review record", "status": "COMPLETED",
                   "conclusion": "SUCCESS", "isRequired": True, "startedAt": "2099-01-01T00:00:05Z", "completedAt": "2099-01-01T00:00:10Z"}
        (self.fake / "threads.json").write_text(self.snapshot([], [rr_pass]))
        base_sha = subprocess.check_output(["git", "-C", str(self.wt), "rev-parse", "main"], text=True).strip()
        env = {**os.environ, "FAKE": str(self.fake), "WT": str(self.wt), "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        for setup in (lambda: ids_file.unlink(missing_ok=True), lambda: ids_file.write_text("")):
            setup()
            r = subprocess.run(
                ["node", str(ops), "record", "1", self.head(), "main", base_sha, "2099-01-01T00:00:00Z", "1", "10"],
                cwd=self.wt, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["status"], "PASS")

    def test_a_failed_body_read_or_write_hands_back_and_keeps_the_body(self) -> None:
        for fail in ("view.fail", "edit.fail"):
            (self.fake / fail).write_text("2")
            r = self.run_workflow([[]], body="Intro\n")["result"]
            self.assertFalse(r["ready"], r)
            self.assertIn("save the returned review", r["handBack"])
            self.assertIn("Rounds used: 1 of 2. Handed back:", r["review"])
            self.assertIn("Clean head: none yet", r["review"])
            self.assertEqual((self.fake / "body.md").read_text(), "Intro\n")
            (self.fake / fail).unlink()

    def test_a_push_during_the_ready_write_is_not_recorded_ready(self) -> None:
        (self.fake / "edit.moves").touch()
        newer = "<!-- converge-pr:review:start -->\nAnother review\n<!-- converge-pr:review:end -->\n"
        (self.fake / "newer").write_text(newer)
        r = self.run_workflow([[]])["result"]
        self.assertFalse(r["ready"], r)
        self.assertIn("moved to " + "e" * 40, r["handBack"])
        self.assertIn("Clean head: none yet\n", r["review"])
        self.assertEqual((self.fake / "body.md").read_text(), newer)

    def test_a_review_of_another_commit_than_the_gated_one_is_refused(self) -> None:
        # HEAD moved between the gate and the review: the reviewed head never passed the gate.
        r = self.run_workflow([[]], gated_head={"codex r1": "c" * 40})["result"]
        self.assertFalse(r["ready"], r)
        self.assertIn("codex r1 reviewed " + self.head() + ", but the gate passed on " + "c" * 40, r["handBack"])

    def test_review_section_is_written_to_the_pr_body_and_read_back(self) -> None:
        body = self.fake / "body.md"
        fixers = {"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}}
        deep = {"1": [{"severity": "P1", "file": "a.go", "line": 3, "title": "bug", "scenario": "s"},
                      {"severity": "P2", "file": "a.go", "title": "b", "scenario": "s"},
                      {"severity": "P3", "file": "a.go", "title": "nit", "scenario": "s"}]}
        for before in ("Intro\r\n", "Intro\n\n<!-- converge-pr:review:start -->\nold\n<!-- converge-pr:review:end -->\nOutro\n"):
            r = self.run_workflow([[]], deep=deep, fixers=fixers, body=before)["result"]
            self.assertTrue(r["ready"] and r["bodyWritten"], r)
            text = body.read_text()
            self.assertEqual(text.count("<!-- converge-pr:review:start -->"), 1, text)
            self.assertTrue(text.startswith("Intro\n") and "old" not in text, text)
            self.assertEqual("Outro" in text, "Outro" in before)
            self.assertIn(r["review"], text)
            for want in ("Codex 0, Opus 3, 1 to fix: D1.1 P1", "Verified " + self.head()[:12],
                         "Rounds used: 1 of 2. Ready.\nClean head: " + self.head(), "- D1.1 P1 a.go:3: bug (test: t)",
                         "- D1.3 P3 a.go: nit", "- D1.2 P2 a.go: b"):
                self.assertIn(want, text)
        # A count pasted after the section, and a body GitHub saved with CRLF, do not override the section's.
        text = (text.replace("Rounds used: 1 of 2", "Rounds used: 2 of 2") + "Rounds used: 0 of 2\n").replace("\n", "\r\n")
        out = self.run_workflow([[]], body=text)
        self.assertEqual(body.read_bytes(), text.encode())
        self.assertIn("already used 2", out["result"]["handBack"])
        self.assertFalse(any(c.startswith(("codex r", "deep review", "write PR body")) for c in out["calls"]))
        # A legacy count outside a marked section that holds none still stops the run.
        out = self.run_workflow([[]], body="Rounds used: 2 of 2\n\n<!-- converge-pr:review:start -->\npending\n<!-- converge-pr:review:end -->\n")
        self.assertIn("already used 2", out["result"].get("handBack", ""))
        self.assertFalse(any(c.startswith(("codex r", "deep review")) for c in out["calls"]))

    def test_open_findings_get_up_to_three_rounds_without_the_owner(self) -> None:
        body = self.fake / "body.md"
        bug = {"severity": "P1", "correctness": True, "file": "a.go", "line": 3, "title": "bug", "scenario": "s"}
        blocked = {"fixer r1": {"outcome": "blocked", "reason": "cannot reproduce", "dispositions": []}}
        out = self.run_workflow([[]], codex={"1": [bug]}, fixers=blocked, body="Intro\n")
        self.assertFalse(out["result"]["ready"], out["result"])
        self.assertEqual(out["result"]["roundsUsed"], 1)
        self.assertIn("Rounds used: 1 of 2. Handed back:", body.read_text())
        # A round that fails before its review keeps the count and the open finding.
        saved = body.read_text()
        failed = self.run_workflow([[]], gate="false", body=saved)
        self.assertFalse(failed["result"]["ready"], failed["result"])
        self.assertEqual(failed["result"]["roundsUsed"], 1)
        self.assertEqual(body.read_text(), saved)
        last = self.run_workflow([[]], codex={"1": [bug]}, fixers=blocked, body=saved)
        self.assertEqual(last["result"]["roundsUsed"], 2)
        spent = self.run_workflow([[]], body=body.read_text())
        self.assertIn("already used 2", spent["result"]["handBack"])
        self.assertEqual(spent["calls"], ["fetch base"])

    def test_a_failed_later_round_keeps_the_clean_head(self) -> None:
        body = self.fake / "body.md"
        self.assertTrue(self.run_workflow([[]], body="Intro\n")["result"]["ready"])
        saved = body.read_text()
        failed = self.run_workflow([[]], gate="false", body=saved)
        self.assertFalse(failed["result"]["ready"], failed["result"])
        self.assertEqual(body.read_text(), saved)

    def test_a_resumed_round_counts_once(self) -> None:
        self.size_repo()
        deep = {"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]}
        fixers = {"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}}
        prior = "<!-- converge-pr:review:start -->\nRounds used: 1 of 3. Handed back: x\nClean head: none yet\n<!-- converge-pr:review:end -->\n"
        out = self.run_workflow([[]], base="base", nulls=["closure r1"], deep=deep, fixers=fixers, body=prior)
        self.assertTrue(out["result"]["resume"], out["result"])
        self.assertEqual(out["result"]["roundsUsed"], 2)
        resumed = self.run_workflow([[]], base="base", body=(self.fake / "body.md").read_text(), deepReview=True)
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertEqual(resumed["result"]["roundsUsed"], 2)

    def test_a_round_interrupted_before_the_upgrade_counts_once(self) -> None:
        self.size_repo()
        out = self.run_workflow([[]], base="base", nulls=["deep review r1"], deepReview=True)
        self.assertEqual(out["result"]["roundsUsed"], 1)
        # Versions before 0.17 saved the primary review and roundsUsed, with no other mark of the round.
        checkpoint = Path(subprocess.check_output(["git", "-C", self.wt, "rev-parse", "--absolute-git-dir"], text=True).strip()) / "converge-interrupted.json"
        state = json.loads(checkpoint.read_text())
        state["saved"].pop("round", None)
        checkpoint.write_text(json.dumps(state))
        token = subprocess.check_output(["git", "hash-object", checkpoint], text=True).strip()
        body = (self.fake / "body.md").read_text().replace(out["result"]["resume"], token).replace("Rounds used: 1 of 3", "Rounds used: 1 of 1")
        resumed = self.run_workflow([[]], base="base", body=body, deepReview=True)
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("codex r1", resumed["calls"])
        self.assertEqual(resumed["result"]["roundsUsed"], 1)

    def test_a_round_resumed_after_the_draft_moved_counts_once(self) -> None:
        self.size_repo()
        body = self.fake / "body.md"
        start, end = "<!-- converge-pr:review:start -->", "<!-- converge-pr:review:end -->"
        checkpoint = Path(subprocess.check_output(["git", "-C", self.wt, "rev-parse", "--absolute-git-dir"], text=True).strip()) / "converge-interrupted.json"
        for prior, legacy in ((0, False), (0, True), (1, False)):
            with self.subTest(prior=prior, legacy=legacy):
                before = f"{start}\nRounds used: {prior} of 2. Handed back: x\nClean head: none yet\n{end}\n" if prior else "Intro\n"
                out = self.run_workflow([[]], base="base", nulls=["deep review r1"], deepReview=True, sync=True, body=before)
                self.assertIn("the draft moved before review", out["result"]["handBack"])
                self.assertEqual(out["result"]["roundsUsed"], prior + 1)
                text = body.read_text()
                if legacy:
                    # Versions before 0.17 saved this checkpoint without counting its review.
                    state = json.loads(checkpoint.read_text())
                    state["roundsUsed"] = 0
                    checkpoint.write_text(json.dumps(state))
                    token = subprocess.check_output(["git", "hash-object", checkpoint], text=True).strip()
                    text = text.replace(out["result"]["resume"], token).replace("Rounds used: 1 of 2", "Rounds used: 0 of 1")
                resumed = self.run_workflow([[]], base="base", body=text, deepReview=True)
                self.assertTrue(resumed["result"]["ready"], resumed["result"])
                self.assertNotIn("codex r1", resumed["calls"])
                self.assertEqual(resumed["result"]["roundsUsed"], prior + 1)
                self.assertIn(f"Rounds used: {prior + 1} of 2. Ready.", body.read_text())
        spent = self.run_workflow([[]], base="base", body=body.read_text())
        self.assertIn("the owner decides", spent["result"]["handBack"])
        self.assertEqual(spent["calls"], ["fetch base"])
        # Nothing can resume a moved round whose reviewers all answered, so it keeps the earlier section and count.
        before = f"{start}\nRounds used: 1 of 3. Ready.\nClean head: {self.head()} from {self.head('base')}\n{end}\n"
        moved = self.run_workflow([[]], base="base", deepReview=True, sync=True, body=before)
        self.assertIn("the draft moved before review", moved["result"]["handBack"])
        self.assertEqual(moved["result"]["roundsUsed"], 1)
        self.assertEqual(body.read_text(), before)

    def test_a_primary_outage_in_a_later_round_keeps_the_clean_head_body(self) -> None:
        body = self.fake / "body.md"
        self.assertTrue(self.run_workflow([[]], body="Intro\n")["result"]["ready"])
        saved = body.read_text()
        failed = self.run_workflow([[]], body=saved, deepReview=True, codex_fail=["codex r1"])
        self.assertIn("deep review r1", failed["calls"])
        self.assertFalse(failed["result"]["ready"], failed["result"])
        self.assertEqual(failed["result"]["roundsUsed"], 1)
        self.assertEqual(body.read_text(), saved)

    def test_a_later_round_body_keeps_open_follow_up_blockers_and_their_count(self) -> None:
        body = self.fake / "body.md"
        self.assertTrue(self.run_workflow([[]], body="Intro\n")["result"]["ready"])
        old, mid, new = "a" * 40, "b" * 40, "c" * 40
        block = lambda head, since, *rows: "".join(f"{r}\n" for r in (
            f"> Follow-up review — Codex reviewed {head} since {since} against {old}: {len(rows)} findings, {len(rows)} counted.",
            "> Outcome 1: checked", *(f"> - {r}" for r in rows)))
        settled = block(mid, old, "[P1] [correctness] settled bug (a.go:1)")
        verified = block(new, old)
        blocker = block(self.head(), new, "[P1] [correctness] follow-up bug (a.go:3)", "[P2] [correctness] note (a.go:4)")
        end = "<!-- converge-pr:review:end -->"
        clean = body.read_text()
        for blocks, still_open in ((settled + verified + blocker, True), (settled + verified, False)):
            followed = clean.replace(end, f"\nFollow-ups used: 2 of 2.\n{blocks}{end}")
            out = self.run_workflow([[]], body=followed, fixers={"fixer r1": {"outcome": "blocked", "reason": "still broken"}})
            self.assertEqual(out["result"]["ready"], not still_open, out["result"])
            self.assertNotIn("deep review r1", out["calls"])
            text = body.read_text()
            self.assertEqual("- R1 P1 prior review: [correctness] follow-up bug (a.go:3)" in text, still_open)
            self.assertEqual("A1 P2 prior review: [correctness] note (a.go:4)" in text, still_open)
            self.assertNotIn("settled bug", text)
            self.assertRegex(text, r"(?m)^Rounds used: 2 of 2\..*\nFollow-ups used: 2 of 2\.\nClean head: ")

    def test_interrupted_bot_triage_does_not_republish_a_verified_fix(self) -> None:
        self.size_repo()
        threads = [[thread(1, "**Check**")]]
        out = self.run_workflow(threads, base="base", nulls=["bot fixer"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertIn("publish 1", out["calls"])
        self.assertEqual(self.head("work"), self.head())
        body = (self.fake / "body.md").read_text()
        resumed = self.run_workflow(threads, base="base", body=body, deepReview=True,
                                    fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("publish 1", resumed["calls"])
        self.assertNotIn("closure r1", resumed["calls"])

    def test_moved_remote_blocks_publication(self) -> None:
        draft = self.head()
        out = self.run_workflow([[]], moves=["closure r1"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertIn("could not confirm publication", out["result"]["handBack"])
        self.assertEqual(out["result"]["fixed"], [])
        self.assertEqual([f["id"] for f in out["result"]["open"]], ["D1.1"])
        self.assertEqual(self.head("work"), draft)

    def test_failed_push_keeps_accepted_rejection_out_of_open_findings(self) -> None:
        draft = self.head()
        bug = {"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}
        out = self.run_workflow(
            [[]], moves=["publish 1"], deep={"1": [bug, {**bug, "title": "other"}]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]}},
        )
        self.assertIn("arbiter D1.2", out["calls"])
        self.assertIn("could not confirm publication", out["result"]["handBack"])
        self.assertEqual(self.head("work"), draft)
        self.assertEqual(out["result"]["fixed"], [])
        self.assertEqual([f["id"] for f in out["result"]["open"]], ["D1.1"])
        self.assertIn("D1.2", out["result"]["rejected"][0])

    def test_rebased_target_before_publication_leaves_draft_untouched(self) -> None:
        base = self.size_repo()
        draft = self.head()
        out = self.run_workflow([[]], base=base, rebase="publish 1",
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertIn("publish 1", out["calls"])
        self.assertEqual(self.head("base"), self.head("HEAD~3"))
        self.assertEqual(self.head("work"), draft)
        self.assertFalse(out["result"]["ready"])

    def test_rebased_target_before_ready_write_blocks_clean_head(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(), rebase="write PR body")
        self.assertFalse(out["result"]["ready"])
        self.assertIn("Clean head: none yet", out["result"]["review"])
        self.assertEqual((self.fake / "body.md").read_text(), "")

    def test_retarget_before_replies_leaves_threads_untouched(self) -> None:
        out = self.run_workflow([[thread(1, "**Wrong**")]], replyBots=True, retarget="reply to bot threads",
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertIn("publish 1", out["calls"])
        self.assertIn("bot fixer", out["calls"])
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(self.mutations(), [])

    def test_moved_head_before_replies_leaves_threads_untouched(self) -> None:
        out = self.run_workflow([[thread(1, "**Wrong**")]], replyBots=True, moves=["reply to bot threads"],
                                fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(self.mutations(), [])

    def test_branch_update_between_fetch_and_review_stops_publication(self) -> None:
        draft = self.head()
        out = self.run_workflow([[]], sync=True)
        self.assertNotEqual(self.head(), draft)
        self.assertFalse(out["result"]["ready"])
        self.assertIn("Clean head: none yet", out["result"]["review"])

    def test_retarget_before_publication_leaves_draft_untouched(self) -> None:
        draft = self.head()
        out = self.run_workflow([[]], retarget="closure r1",
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertIn("publish 1", out["calls"])
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(self.head("work"), draft)

    def test_retarget_before_ready_write_blocks_clean_head(self) -> None:
        out = self.run_workflow([[]], retarget="write PR body")
        self.assertFalse(out["result"]["ready"])
        self.assertIn("Clean head: none yet", out["result"]["review"])
        self.assertEqual((self.fake / "body.md").read_text(), "")

    def test_head_repository_default_branch_is_never_pushed(self) -> None:
        draft = self.head()
        (self.fake / "default").write_text("work")
        out = self.run_workflow([[thread(1, "**Fix**")]],
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertIn("publish bots", out["calls"])
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(self.head("work"), draft)
        self.assertIn(f"Local candidate: `{self.head()}` (publication could not be confirmed; check local and remote heads).", out["result"]["handoff"])
        self.assertNotIn("not published to the PR", out["result"]["handoff"])
        self.assertNotIn("Verified locally, not published", out["result"]["handoff"])
        self.assertIn("| B1 P2 Fix (a.go:11) | Open | Workflow evidence: Verified locally; publication unconfirmed", out["result"]["handoff"])

    def test_push_url_must_be_on_the_pr_host(self) -> None:
        self.size_repo()
        (self.fake / "ssh.work").write_text("github.com")
        (self.fake / "ssh.443").write_text("ssh.github.com")
        (self.fake / "ssh.mirror").write_text("git.example")
        real = shutil.which("git")
        (self.bin / "git").write_text(f"""#!/bin/sh
[ "$1 $2" != "remote get-url" ] || exec cat "$FAKE/pushurl"
exec {real} "$@"
""")
        (self.bin / "git").chmod(0o755)
        for url, allowed in (("https://github.com/o/r.git", True), ("https://me:tok@GitHub.com/o/r/", True),
                             ("git@work:o/r.git", True), ("ssh://git@443:443/o/r", True),
                             ("https://git.example/o/r.git", False), ("https://github.com@git.example/o/r", False),
                             ("https://github.com:8443/o/r", False), ("git@mirror:o/r.git", False),
                             ("ssh://git@git.example/o/r", False), (f"file://{self.tmp}/o/r", False), (f"{self.tmp}/o/r", False)):
            with self.subTest(url=url):
                self.git("config", f"url.{self.wt}.insteadOf", "https://github.com/o/r")
                self.git("config", "--add", f"url.{self.wt}.insteadOf", url)  # every destination would take the push
                (self.fake / "pushurl").write_text(url + "\n")
                draft = self.head()
                out = self.run_workflow([[]], base="base",
                                        deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                        fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
                self.assertIn("publish 1", out["calls"])
                self.assertEqual(out["result"]["ready"], allowed, out["result"])
                self.assertEqual(self.head("work"), self.head() if allowed else draft)
                self.git("config", "--unset-all", f"url.{self.wt}.insteadOf")

    def test_same_branch_name_on_a_fork_is_a_separate_destination(self) -> None:
        self.size_repo()
        parent = self.tmp / "parent"
        self.git("clone", "--bare", str(self.wt), str(parent))
        subprocess.run(["git", "-C", parent, "branch", "work", "base"], check=True)
        self.git("config", f"url.{parent}.insteadOf", "https://github.com/up/r")
        (self.fake / "url").write_text("https://github.com/up/r/pull/7\n")
        (self.fake / "fork").write_text(str(parent))
        out = self.run_workflow([[thread(1, "**Fix**")]], base="work",
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(self.head("work"), self.head())
        self.assertEqual(self.git("ls-remote", str(parent), "refs/heads/work").split()[0], self.head("base"))

    def test_deleted_branch_is_not_recreated_during_publication(self) -> None:
        self.size_repo()
        wrap = self.bin / "git"
        wrap.write_text(f"""#!/bin/sh
if [ "$1" = push ]; then
  {shutil.which("git")} update-ref -d refs/heads/work || exit 1
  touch "$FAKE/deleted"
fi
exec {shutil.which("git")} "$@"
""")
        wrap.chmod(0o755)
        out = self.run_workflow([[thread(1, "**Fix**")]], base="base",
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertTrue((self.fake / "deleted").exists())
        self.assertEqual(self.git("branch", "--list", "work"), "")
        self.assertFalse(out["result"]["ready"])

    def test_publication_does_not_follow_annotated_tags(self) -> None:
        self.size_repo()
        self.git("branch", "work")
        dest = self.tmp / "remote.git"
        self.git("clone", "--bare", str(self.wt), str(dest))
        (self.fake / "origin").write_text(str(dest))
        self.git("tag", "-a", "release", "-m", "local only")
        self.git("config", "push.followTags", "true")
        out = self.run_workflow([[thread(1, "**Fix**")]], base="base", protectedPaths=["tests2/"],
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertIn("publish bots", out["calls"])
        self.assertEqual(self.git("ls-remote", str(dest), "refs/heads/work").split()[0], self.head())
        self.assertEqual(self.git("ls-remote", "--tags", str(dest)), "")

    def test_delayed_pr_head_does_not_lose_a_verified_push(self) -> None:
        (self.fake / "lag").touch()
        (self.fake / "q1.json").write_text(self.snapshot([], []))
        out = self.run_workflow([[]], deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertEqual(self.head("work"), self.head())
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(out["calls"].count("publish 1"), 1)
        self.assertEqual(self.polls(), 2)

    def test_delayed_pr_head_after_bot_fix_resumes_before_replies(self) -> None:
        self.size_repo()
        threads = [[thread(1, "**Fix**"), thread(2, "**Wrong**")]]
        (self.fake / "lag").touch()
        out = self.run_workflow(threads, base="base", replyBots=True,
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t"), disp("B2", "rejected")]}})
        self.assertIn("publish bots", out["calls"])
        self.assertEqual(self.head("work"), self.head())
        self.assertEqual(self.mutations(), [])
        self.assertTrue(out["result"]["resume"])
        resume_body = (self.fake / "body.md").read_text()
        (self.fake / "lag").unlink()
        # Adding one unrelated thread preserves unchanged Fixed/Rejected rows without duplicating or overwriting them.
        added = self.run_workflow([[thread(1, "**Fix**"), thread(2, "**Wrong**"), thread(3, "**Extra**")]],
                                  base="base", replyBots=True, body=resume_body, deepReview=True)
        self.assertFalse(added["result"]["ready"])
        self.assertIn("bot threads changed", added["result"]["handBack"])
        ah = added["result"]["handoff"]
        self.assertIn(f"Published bot fixes: `{self.head()}` (verified by closure rbots).", ah)
        self.assertIn("| B1 P2 Fix (a.go:11) | Fixed | Workflow evidence:", ah)
        self.assertNotIn("B1 (current)", ah)
        self.assertIn("| B2 P2 Wrong (a.go:12) | Rejected | Workflow evidence: rejected B2 |", ah)
        self.assertIn("| B3 P2 Extra (a.go:13) | Open | Still unresolved. |", ah)
        # Replacing/editing a settled thread (even a body-only edit keeping the title) lists the changed thread separately.
        changed = self.run_workflow([[thread(1, "**Fix**\n\nupdated body")]], base="base", replyBots=True,
                                    body=resume_body, deepReview=True)
        self.assertFalse(changed["result"]["ready"])
        self.assertIn("| B1 P2 Fix (a.go:11) | Fixed | Workflow evidence:", changed["result"]["handoff"])
        self.assertIn("| B1 (current) P2 Fix (a.go:11) | Open | Still unresolved. |", changed["result"]["handoff"])
        resumed = self.run_workflow(threads, base="base", replyBots=True, body=resume_body, deepReview=True)
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertFalse(any("fixer" in c or "publish" in c for c in resumed["calls"]))
        self.assertEqual(len(self.mutations()), 2)
        self.assertEqual(resumed["result"]["handoff"].count(f"Published bot fixes: `{self.head()}`"), 1)

    def test_bot_fix_can_move_its_own_thread_during_head_lag(self) -> None:
        comment = thread(1, "**Fix**")
        (self.fake / "lag").touch()
        out = self.run_workflow([[comment]], replyBots=True,
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertEqual(self.head("work"), self.head())
        self.assertEqual(self.mutations(), [])
        self.assertTrue(out["result"]["resume"])
        (self.fake / "lag").unlink()
        resumed = self.run_workflow([[{**comment, "line": None}]], replyBots=True, body=(self.fake / "body.md").read_text())
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertFalse(any("fixer" in c or "publish" in c for c in resumed["calls"]))
        self.assertEqual(len(self.mutations()), 1)

    def test_delayed_pr_head_during_bot_read_resumes_without_pushing(self) -> None:
        self.size_repo()
        for n in range(1, 4):
            (self.fake / f"q{n}.json").write_text(self.snapshot([], []))
        out = self.run_workflow([[]], base="base", deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertFalse(out["result"]["ready"])
        self.assertEqual(self.head("work"), self.head())
        self.assertTrue(out["result"]["resume"])
        resumed = self.run_workflow([[]], base="base", body=(self.fake / "body.md").read_text(), deepReview=True)
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("publish 1", resumed["calls"])

    def test_frozen_acceptance_change_never_reaches_the_remote(self) -> None:
        draft = self.head()
        out = self.run_workflow([[]], protectedPaths=["a.go"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed")]}})
        self.assertIn("frozen acceptance", out["result"]["handBack"])
        self.assertNotIn("publish 1", out["calls"])
        self.assertEqual(self.head("work"), draft)

    def test_frozen_file_in_submodule_blocks_a_gitlink_update(self) -> None:
        self.size_repo()
        old, new = self.head("base"), self.head()
        (self.wt / "sub").mkdir()
        self.git("update-index", "--add", "--cacheinfo", f"160000,{old},sub")
        self.git("commit", "-qm", "pin submodule")
        draft = self.head()
        out = self.run_workflow([[]], base="base", protectedPaths=["sub/a.go"],
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "gitlink": new, "dispositions": [disp("D1.1", "fixed", test="t")]}})
        self.assertEqual(self.head("HEAD:sub"), new)
        self.assertEqual(self.head("work"), draft)
        self.assertIn("frozen acceptance", out["result"]["handBack"])

    def test_green_gate_cannot_publish_a_weakened_contract(self) -> None:
        draft = self.head()
        fx_disp = [disp("D1.1", "fixed", test="t")]
        out = self.run_workflow([[]], preserved=False, done="preserve automatic help",
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": fx_disp},
                                        "fixer r1 repair": {"commit": True, "dispositions": fx_disp}})
        for label in ("codex r1", "deep review r1", "fixer r1", "closure r1", "fixer r1 repair", "closure r1 repair"):
            self.assertIn("preserve automatic help", out["prompts"][label])
        self.assertIn("the help hint regressed", out["prompts"]["fixer r1 repair"])
        self.assertFalse(out["result"]["ready"])
        self.assertIn("the help hint regressed", out["result"]["handBack"])
        self.assertEqual(self.head("work"), draft)
        self.assertNotEqual(self.head(), draft)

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
        moved = self.snapshot([thread(2, "**B**")], [CODERABBIT]).replace(self.head(), "c" * 40)
        (self.fake / "q1.json").write_text(self.snapshot([thread(1, "**A**")], [CODERABBIT]) + moved)
        out = self.run_workflow([[]])
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(self.polls(), 2)

    def test_retarget_during_check_reads_leaves_the_prior_body_intact(self) -> None:
        moved = json.loads(self.snapshot([], []))
        moved["data"]["node"]["baseRefName"] = "other"
        for page in (1, 2):
            (self.fake / "n").unlink(missing_ok=True)
            for n in range(page, page + 3):
                (self.fake / f"q{n}.json").write_text(json.dumps(moved))
            if page == 2:
                (self.fake / "q1.json").unlink()
            result = self.run_workflow([[]], more_contexts=True, body="original")["result"]
            self.assertFalse(result["ready"])
            self.assertEqual((self.fake / "body.md").read_text(), "original")
            self.assertFalse(result.get("resume"))
            self.assertIn("base moved", result["handBack"])

    def test_rebased_target_during_check_reads_leaves_the_prior_body_intact(self) -> None:
        failing = {"__typename": "CheckRun", "id": "C1", "name": "unit-tests", "status": "COMPLETED", "conclusion": "FAILURE",
                   "isRequired": True, "startedAt": "2026-12-16T01:00:00Z", "completedAt": "2026-12-16T01:00:05Z"}
        self.size_repo()
        for step, more in (("read bots", False), ("check CI", True), ("write PR body", False)):
            with self.subTest(step=step):
                self.git("branch", "-f", "base", "HEAD~1")
                out = self.run_workflow([[]], base="base", rebase=step, contexts=[CODERABBIT, failing], more_contexts=more, body="original")
                self.assertIn(step, out["calls"])
                self.assertFalse(out["result"]["ready"])
                self.assertIn("base moved", out["result"]["handBack"])
                self.assertEqual((self.fake / "body.md").read_text(), "original")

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

    def test_p1_bot_thread_is_settled_with_independent_verification_or_arbitration(self) -> None:
        saved = self.wt / ".git" / "converge-bot-threads.json"
        saved.touch()
        saved.chmod(0o644)
        body = '<!-- x -->\n\n**<picture><img alt=""></picture> Major** · **Correctness**\n\n**Race**'
        # Rejecting a P1 bot thread requires independent arbitration; upheld dispute stays open without publishing.
        upheld = self.run_workflow(
            [[thread(1, body)]],
            fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]},
                    "bot fixer repair": {"dispositions": [disp("B1", "rejected")]}},
            arbiter={"verdict": "finding-stands", "reason": "race still present"},
        )
        self.assertFalse(upheld["result"]["ready"])
        self.assertIn("bot fixer", upheld["calls"])
        self.assertIn("arbiter B1", upheld["calls"])
        self.assertEqual([f["title"] for f in upheld["result"]["open"]], ["Race"])
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(saved.read_text())[0]["scenario"], body)
        # Confirmed stale P1 bot thread clears after arbiter agrees.
        stale = self.run_workflow([[thread(1, body)]], fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}},
                                  arbiter={"verdict": "rejection-valid", "reason": "already fixed"})
        self.assertTrue(stale["result"]["ready"], stale["result"])
        self.assertIn("arbiter B1", stale["calls"])
        # Real in-scope P1 bot thread fixed and verified locally before pushing.
        fixed = self.run_workflow([[thread(1, body)]],
                                  fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertTrue(fixed["result"]["ready"], fixed["result"])
        self.assertIn("closure rbots", fixed["calls"])
        self.assertIn("publish bots", fixed["calls"])

    def test_review_threads_are_read_across_pages(self) -> None:
        (self.fake / "q1.json").write_text(self.snapshot([thread(1, "**A**")], [CODERABBIT])
                                           + self.snapshot([thread(2, "**B**")], [CODERABBIT]))
        out = self.run_workflow([[]], replyBots=True,
                                fixers={"bot fixer": {"dispositions": [disp("B1", "rejected"), disp("B2", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(len(self.mutations()), 2)

    def test_p1_findings_require_arbiter_while_p2_p3_correctness_stay_advisory(self) -> None:
        nit = {"severity": "P3", "correctness": False, "file": "a.go", "title": "nit", "scenario": "s"}
        p2_corr = {"severity": "P2", "correctness": True, "file": "a.go", "title": "minor correctness", "scenario": "s"}
        p0_bug = {"severity": "P0", "correctness": False, "file": "a.go", "title": "Auth bypass", "scenario": "s"}
        p1_bug = {"severity": "P1", "correctness": True, "file": "a.go", "title": "A second record overwrites the first", "scenario": "s"}
        out = self.run_workflow([[]], codex={"1": [nit] * 10 + [p2_corr, p0_bug, p1_bug]}, deep={"1": [p2_corr, p1_bug]},
                                fixers={"fixer r1": {"dispositions": [disp("C1.12", "rejected"), disp("C1.13", "rejected"), disp("D1.2", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(sorted(c for c in out["calls"] if c.startswith("arbiter")), ["arbiter C1.12", "arbiter C1.13", "arbiter D1.2"])
        self.assertIn("[correctness] A second record overwrites the first", out["result"]["review"])
        self.assertEqual(len(out["result"]["followUps"]), 12)

    def test_standalone_risk_survives_a_cache_miss(self) -> None:
        body = ("<!-- converge-pr:review:start -->\n### Review\n"
                "- [P1] [correctness] Shared records overlap (a.go:3)\nClean head: none yet\n"
                "<!-- converge-pr:review:end -->\n")
        failed = self.run_workflow([[]], body=body, codex_fail=["codex r1"])
        self.assertFalse(failed["result"]["ready"])
        self.assertEqual((self.fake / "body.md").read_text(), body)
        out = self.run_workflow([[]], body=body, risk={"risky": False, "reason": "none"},
                                fixers={"fixer r1": {"outcome": "blocked"}})
        self.assertFalse(out["result"]["ready"])
        self.assertIn("Shared records overlap", out["prompts"]["fixer r1"])
        self.assertIn("Shared records overlap", out["result"]["review"])

    def test_a_p1_follow_up_cannot_clear_the_head(self) -> None:
        risk = {"severity": "P1", "correctness": True, "file": "a.go", "title": "Adjacent data overwritten", "scenario": "s"}
        out = self.run_workflow([[]], codex={"1": [risk]},
                                fixers={"fixer r1": {"dispositions": [disp("C1.1", "follow-up")]}})
        self.assertFalse(out["result"]["ready"], out)
        self.assertIn("Clean head: none yet", out["result"]["review"])
        self.assertIn("[correctness] Adjacent data overwritten", out["result"]["review"])

    def test_every_judging_agent_is_told_to_keep_waits_under_the_cache_lifetime(self) -> None:
        out = self.run_workflow([[thread(1, "**A**")]], base=self.size_repo(),
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "a", "scenario": "s"},
                                            {"severity": "P1", "file": "a.go", "title": "b", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t"), disp("D1.2", "rejected")]},
                                        "bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        for label in ("deep review r1", "fixer r1", "closure r1", "arbiter D1.2", "bot fixer"):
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
        out = self.run_workflow([[]], base=self.size_repo())
        self.assertEqual(out["result"]["history"][:1], ["Draft: 1 non-test lines (1 added, 0 deleted, 50 moved; 2 files). Risk: changes state"])
        # A dropped "No newline at end of file" marker is an edit, not a move.
        (self.wt / "e.go").write_text("last()\n")
        self.git("commit", "-q", "-am", "eol")
        out = self.run_workflow([[]], base="base")
        self.assertIn("Draft: 3 non-test lines (2 added, 1 deleted, 50 moved; 3 files)", out["result"]["review"])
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
        out = self.run_workflow([[]], base="base2")
        self.assertIn("Draft: 56 non-test lines (28 added, 28 deleted, 300001 moved; 4 files)", out["result"]["review"])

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
        out = self.run_workflow([[]], base="base3")
        self.assertIn("Draft: 16 non-test lines (9 added, 7 deleted, 8 moved; 2 files)", out["result"]["review"])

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
        out = self.run_workflow([[]], base="base4")
        self.assertIn("Draft: 1 non-test lines (0 added, 1 deleted, 70 moved; 12 files)", out["result"]["review"])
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
        out = self.run_workflow([[]], base="base5")
        self.assertIn("Draft: 16 non-test lines (8 added, 8 deleted, 0 moved; 2 files)", out["result"]["review"])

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

    @unittest.skipUnless(shutil.which("zsh"), "needs zsh")
    def test_steps_run_in_zsh(self) -> None:
        # Agents' shells are often zsh, where an unmatched glob is an error, not itself.
        out = self.run_workflow([[thread(1, "**A**")]], base=self.size_repo(), zsh=True,
                                fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn("Draft: 1 non-test lines", out["result"]["review"])

    def test_the_record_names_the_reviewer_that_ran(self) -> None:
        out = self.run_workflow([[]], reviewer="Claude Opus (Codex over its limit)", codex={"1": [{"severity": "P3", "file": "a.go", "line": 0, "title": "nit", "scenario": "s"}]})
        self.assertIn("Round 1 at " + self.head()[:12] + ": Claude Opus (Codex over its limit) 1, 0 to fix:", out["result"]["review"])

    def test_small_clean_change_takes_four_agents(self) -> None:
        out = self.run_workflow([[]], base=self.size_repo(), risk={"risky": False, "reason": "none"})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(out["calls"], ["fetch base", "codex r1", "read bots", "write PR body"])
        self.assertEqual(out["agentTypes"], {})  # a read-only agent type may refuse a step's fetch, marker or body write

    def test_size_and_advisory_findings_do_not_trigger_edits(self) -> None:
        opts = dict(base=self.size_repo(extra=50), risk={"risky": False, "reason": "none"}, budget={"lines": 1})
        out = self.run_workflow([[]], codex={"1": [{"severity": "P2", "file": "a.go", "title": "simplify"}]}, **opts)
        self.assertTrue(out["result"]["ready"])
        self.assertIn("51 non-test lines", out["result"]["review"])
        self.assertIn("budget 1 lines", out["result"]["review"])
        self.assertEqual(out["calls"], ["fetch base", "codex r1", "read bots", "write PR body"])
        asked = self.run_workflow([[]], deepReview=True, **opts)
        self.assertIn("deep review r1", asked["calls"])

    def test_base_is_the_fetched_remote_branch(self) -> None:
        self.size_repo()
        up = self.tmp / "up"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.wt), str(up)], check=True)
        subprocess.run(["git", "-C", str(self.wt), "remote", "set-url", "origin", str(up)], check=True)
        (self.fake / "fork").write_text(str(up))  # GitHub answers from its own branches, not the local ones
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
        out = self.run_workflow([[]], base="base", risk={"risky": False, "reason": "none"}, path=path)
        self.assertIn("Draft: 1 non-test lines", out["result"]["review"])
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
        out = self.run_workflow([[]], base="base", risk={"risky": False, "reason": "none"})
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
        tip = git(clone, "rev-parse", "HEAD")
        git(self.wt, "cat-file", "-e", tip)  # fetched
        self.assertEqual(self.reviews()[-1].split()[0], git(self.wt, "merge-base", tip, "HEAD"))

    def test_fetch_head_base_is_the_callers(self) -> None:
        self.size_repo()
        git = lambda *a: subprocess.run(["git", "-C", str(self.wt), *a], check=True, capture_output=True, text=True).stdout.strip()
        git("fetch", "-q", str(self.wt), "base")
        (self.fake / "target").write_text("base")
        out = self.run_workflow([[]], base="FETCH_HEAD", risk={"risky": False, "reason": "none"}, )
        self.assertEqual(self.reviews()[-1].split()[0], git('rev-parse', 'base'))
        self.assertIn("Draft: 1 non-test lines", out["result"]["review"])

    def test_a_fixer_head_that_fails_the_gate_is_not_ready(self) -> None:
        p1 = {"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "a", "scenario": "s"}
        gate = 'test "$(git log -1 --format=%s)" != grow'
        out = self.run_workflow([[]], base=self.size_repo(), risk={"risky": False, "reason": "none"}, gate=gate,
                                codex={"1": [p1]}, fixers={
                                    "fixer r1": {"commit": True, "grow": 1, "dispositions": [disp("C1.1", "fixed", test="t")]},
                                    "fixer r1 repair": {"commit": True, "grow": 2, "dispositions": [disp("C1.1", "fixed", test="t")]},
                                })
        self.assertFalse(out["result"]["ready"], out["result"])
        self.assertIn("gate 1 repair failed (exit 1): gate failed", out["result"]["handBack"])
        self.git("reset", "-q", "--hard", "HEAD~2")
        out = self.run_workflow([[thread(1, "**A**")]], gate=gate,
                                fixers={
                                    "bot fixer": {"commit": True, "grow": 1, "dispositions": [disp("B1", "fixed", test="t")]},
                                    "bot fixer repair": {"commit": True, "grow": 2, "dispositions": [disp("B1", "fixed", test="t")]},
                                })
        self.assertFalse(out["result"]["ready"], out["result"])
        self.assertIn("gate bots repair failed (exit 1): gate failed", out["result"]["handBack"])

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
        findings = [{"correctness": True, "severity": "P1", "file": "pkg/" + "deep/" * 68 + f"file{i}.go", "line": i, "title": f"finding {i} " + "x" * 300, "scenario": "s"}
                    for i in range(1, 26)]
        out = self.run_workflow([[]], done="a\nb\nc\nd\ne", codex={"1": findings},
                                fixers={"fixer r1": {"dispositions": [disp(f"C1.{i}", "rejected") for i in range(1, 26)]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        for i in range(1, 26):
            self.assertIn(f'"id": "C1.{i}"', out["prompts"]["fixer r1"])

    def test_invalid_revert_stops_before_verification_or_publication(self) -> None:
        out = self.run_workflow([[thread(1, "**Undo**")]], replyBots=True,
                                deep={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("D1.1", "fixed", test="t")]},
                                        "bot fixer": {"commit": True, "dispositions": [disp("B1", "reverted", causedBy="wrong")]}})
        self.assertEqual(out["calls"].count("bot fixer"), 1)
        self.assertNotIn("attribute B1", out["calls"])
        self.assertNotIn("closure rbots", out["calls"])
        self.assertNotIn("publish bots", out["calls"])
        self.assertIn("without naming a valid fix id", out["result"]["handBack"])
        self.assertEqual([f["id"] for f in out["result"]["open"]], ["B1"])
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.head("work"), self.head("HEAD~1"))

    def test_risky_flag_alone_does_not_trigger_deep_review(self) -> None:
        out = self.run_workflow([[]], risk={"risky": True, "reason": "changes persistence"})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertNotIn("deep review r1", out["calls"])
        asked = self.run_workflow([[]], risk={"risky": True, "reason": "changes persistence"}, deepReview=True)
        self.assertIn("deep review r1", asked["calls"])
        prior_p23 = ("<!-- converge-pr:review:start -->\n### Review\n"
                     "- [P2] [correctness] Advisory note (a.go:3)\n"
                     "- [P3] [correctness] Minor note (a.go:4)\nClean head: none yet\n"
                     "<!-- converge-pr:review:end -->\n")
        # A failed gate/first review without a resume token preserves prior P2/P3 [correctness] findings in the PR body.
        failed_p23 = self.run_workflow([[]], body=prior_p23, gate="false", risk={"risky": False, "reason": "none"})
        self.assertFalse(failed_p23["result"]["ready"])
        self.assertEqual((self.fake / "body.md").read_text(), prior_p23)
        # When deep review succeeds before codex r1 fails, the resume token must be written to the body and resume reuses deep review.
        interrupted_p23 = self.run_workflow([[]], body=prior_p23, deepReview=True, codex_fail=["codex r1"], risk={"risky": False, "reason": "none"})
        self.assertFalse(interrupted_p23["result"]["ready"])
        self.assertTrue(interrupted_p23["result"]["resume"])
        self.assertIn(f"Resume: {interrupted_p23['result']['resume']}", (self.fake / "body.md").read_text())
        resumed_p23 = self.run_workflow([[]], body=(self.fake / "body.md").read_text(), deepReview=True, risk={"risky": False, "reason": "none"})
        self.assertTrue(resumed_p23["result"]["ready"], resumed_p23["result"])
        self.assertNotIn("deep review r1", resumed_p23["calls"])
        self.assertTrue(any("A1 P2" in f and "Advisory note (a.go:3)" in f for f in resumed_p23["result"]["followUps"]))
        skipped_p23 = self.run_workflow([[]], body=prior_p23, risk={"risky": False, "reason": "none"})
        self.assertTrue(skipped_p23["result"]["ready"], skipped_p23["result"])
        self.assertNotIn("deep review r1", skipped_p23["calls"])
        # Prior P2/P3 [correctness] findings stay visible as advisory follow-ups (A1, A2) instead of disappearing silently.
        self.assertTrue(any("A1 P2" in f and "Advisory note (a.go:3)" in f for f in skipped_p23["result"]["followUps"]))
        self.assertTrue(any("A2 P3" in f and "Minor note (a.go:4)" in f for f in skipped_p23["result"]["followUps"]))
        self.assertIn("A1 P2 [correctness] Advisory note (a.go:3)", skipped_p23["result"]["handoff"])
        self.assertIn("Minor note (a.go:4)", skipped_p23["result"]["review"])
        prior_p1_plain = ("<!-- converge-pr:review:start -->\n### Review\n"
                          "- [P1] Unchecked error path (a.go:7)\nClean head: none yet\n"
                          "<!-- converge-pr:review:end -->\n")
        carried_plain = self.run_workflow([[]], body=prior_p1_plain, risk={"risky": False, "reason": "none"},
                                          fixers={"fixer r1": {"dispositions": [disp("R1", "rejected")]}})
        self.assertNotIn("deep review r1", carried_plain["calls"])
        self.assertIn("arbiter R1", carried_plain["calls"])
        prior = ("<!-- converge-pr:review:start -->\n### Review\n"
                 "- [P1] [correctness] Shared records overlap (a.go:3)\nClean head: none yet\n"
                 "<!-- converge-pr:review:end -->\n")
        carried = self.run_workflow([[]], body=prior, risk={"risky": False, "reason": "none"},
                                    fixers={"fixer r1": {"dispositions": [disp("R1", "rejected")]}})
        self.assertNotIn("deep review r1", carried["calls"])

    def test_preflight_blocks_uncommitted_unpushed_and_missing_reviewer(self) -> None:
        saved = "Intro\n"
        (self.wt / "dirty.txt").write_text("x\n")
        dirty = self.run_workflow([[]], body=saved)
        self.assertFalse(dirty["result"]["ready"])
        self.assertEqual(dirty["result"]["roundsUsed"], 0)
        self.assertIn("uncommitted changes", dirty["result"]["handBack"])
        self.assertEqual(dirty["calls"], ["fetch base"])
        (self.wt / "dirty.txt").unlink()

        (self.fake / "prhead").write_text("a" * 40 + "\n")
        unpushed = self.run_workflow([[]], body=saved)
        self.assertFalse(unpushed["result"]["ready"])
        self.assertEqual(unpushed["result"]["roundsUsed"], 0)
        self.assertIn("HEAD does not match the PR head", unpushed["result"]["handBack"])
        self.assertEqual(unpushed["calls"], ["fetch base"])
        (self.fake / "prhead").unlink()

        reviewer = self.home / ".claude/plugins/marketplaces/hashim-workflows/scripts/codex-review.js"
        reviewer_src = reviewer.read_text()
        reviewer.unlink()
        missing = self.run_workflow([[]], body=saved)
        reviewer.write_text(reviewer_src)
        self.assertFalse(missing["result"]["ready"])
        self.assertEqual(missing["result"]["roundsUsed"], 0)
        self.assertIn("reviewer script not found", missing["result"]["handBack"])
        self.assertEqual(missing["calls"], ["fetch base"])

        nocodex = self.tmp / "nocodex"
        nocodex.mkdir()
        for tool in ("git", "node", "jq", "perl", "cat", "cp", "tr", "grep", "awk", "sed", "tail"):
            os.symlink(shutil.which(tool), nocodex / tool)
        os.symlink(self.bin / "gh", nocodex / "gh")
        missing_codex = self.run_workflow([[]], path=str(nocodex), body=saved)
        self.assertFalse(missing_codex["result"]["ready"])
        self.assertEqual(missing_codex["result"]["roundsUsed"], 0)
        self.assertIn("codex is not installed", missing_codex["result"]["handBack"])
        self.assertEqual(missing_codex["calls"], ["fetch base"])

    def test_clean_round_bot_read_failure_saves_resume_and_backs_off(self) -> None:
        sleep_bin = self.tmp / "sleepbin"
        sleep_bin.mkdir()
        (sleep_bin / "sleep").write_text('#!/bin/sh\necho "$1" >> "$FAKE/sleeps"\n')
        (sleep_bin / "sleep").chmod(0o755)
        path = f"{sleep_bin}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}"
        for n in range(1, 4):
            (self.fake / f"q{n}.json").write_text("")
        failed = self.run_workflow([[]], path=path)
        self.assertFalse(failed["result"]["ready"])
        self.assertIn("bot read failed", failed["result"]["handBack"])
        self.assertTrue(failed["result"].get("resume"), failed["result"])
        self.assertEqual((self.fake / "sleeps").read_text().splitlines(), ["2", "4"])
        for n in range(1, 4):
            (self.fake / f"q{n}.json").unlink()
        (self.fake / "n").unlink(missing_ok=True)
        resumed = self.run_workflow([[]], body=(self.fake / "body.md").read_text(), path=path)
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("codex r1", resumed["calls"])
        self.assertIn("read bots", resumed["calls"])

    def test_codex_host_skips_retry_when_worktree_changes_before_or_during_backoff(self) -> None:
        wt2 = self.tmp / "linked-wt"
        subprocess.run(["git", "-C", self.wt, "worktree", "add", "-q", "-b", "linked", str(wt2), "HEAD"], check=True)
        subprocess.run(["git", "-C", wt2, "fetch", "origin"], check=True, capture_output=True)
        subprocess.run(["git", "-C", wt2, "branch", "-u", "origin/main"], check=True, capture_output=True)
        head = subprocess.check_output(["git", "-C", wt2, "rev-parse", "HEAD"], text=True).strip()
        (self.fake / "head").write_text(head)
        (self.fake / "threads.json").write_text(self.snapshot([], []))
        codex = self.bin / "codex"
        codex.write_text(fill(r"""#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]
model = arg("-m")
props = json.loads(Path(arg("--output-schema")).read_text())["properties"]
if "risky" in props:
    head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
    Path(arg("-o")).write_text(json.dumps({
        "head": head, "risky": False, "risk": "none", "design_verdict": "keep", "design_reason": "ok", "evidence": ["checked"],
        "findings": [{"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "bug", "scenario": "s", "origin": "introduced", "faults": 0, "evidence_rung": 3, "contradicts_non_goal": False, "adds": "fix"}],
    }))
    sys.exit(0)
if "case_action" in props:
    Path(arg("-o")).write_text(json.dumps({"case_action": "proceed", "verdicts": [{"id": "C1.1", "verdict": "fix", "reason": "ok"}]}))
    sys.exit(0)
assert arg("--sandbox") == "danger-full-access"
with Path(os.environ["FAKE"], "fixer-calls").open("a") as f:
    print("called", file=f)
if os.environ.get("DIRTY_DURING_BACKOFF"):
    subprocess.Popen(["sh", "-c", f"sleep 0.3; echo late > {arg('-C')}/late.txt"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
else:
    (Path(arg("-C")) / "partial.txt").write_text("dirty\n")
print("ERROR: 429 rate limit exceeded; retry-after 2s", file=sys.stderr)
sys.exit(1)
"""))
        codex.chmod(0o755)
        args = dict(wt=str(wt2), base="main", pr=1, gate="true", done="x")
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        env = {**base_env, "WT": str(wt2), "FAKE": str(self.fake), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "HOME": str(self.home), "GIT_CONFIG_GLOBAL": "/dev/null"}
        run = subprocess.run(["node", ROOT / "scripts/converge-pr.js"], input=json.dumps(args), text=True,
                             env=env, capture_output=True)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(len((self.fake / "fixer-calls").read_text().splitlines()), 1)

        (wt2 / "partial.txt").unlink()
        (self.fake / "fixer-calls").unlink()
        (self.fake / "body.md").write_text("")
        run2 = subprocess.run(["node", ROOT / "scripts/converge-pr.js"], input=json.dumps(args), text=True,
                              env={**env, "DIRTY_DURING_BACKOFF": "1"}, capture_output=True)
        self.assertEqual(run2.returncode, 1)
        self.assertEqual(len((self.fake / "fixer-calls").read_text().splitlines()), 1)
        self.assertIn("worktree changed before rate-limit retry", run2.stderr + run2.stdout)

    def test_failed_required_check_blocks_ready_and_pending_is_listed(self) -> None:
        fail_ctx = {"__typename": "CheckRun", "id": "C1", "name": "unit-tests", "status": "COMPLETED",
                    "conclusion": "FAILURE", "isRequired": True, "startedAt": "2026-12-16T01:00:00Z", "completedAt": "2026-12-16T01:00:05Z"}
        # A newer passing StatusContext with the same name must not hide a failed CheckRun.
        same_name_status = {"__typename": "StatusContext", "id": "S1", "context": "unit-tests", "state": "SUCCESS",
                            "isRequired": True, "createdAt": "2026-12-16T01:00:10Z"}
        failed = self.run_workflow([[]], contexts=[CODERABBIT, fail_ctx, same_name_status])
        self.assertFalse(failed["result"]["ready"])
        self.assertIn("required check(s) failed", failed["result"]["handBack"])
        self.assertIn("unit-tests", failed["result"]["handBack"])
        self.assertIn("Clean head: none yet", failed["result"]["review"])
        self.assertTrue(failed["result"].get("resume"))
        # Rerunning after the flaky required check turns green on the same SHA completes without re-reviewing.
        pass_ctx = {**fail_ctx, "id": "C1_OK", "conclusion": "SUCCESS", "startedAt": "2026-12-16T01:05:00Z"}
        recovered = self.run_workflow([[]], contexts=[CODERABBIT, pass_ctx, same_name_status],
                                      body=(self.fake / "body.md").read_text())
        self.assertTrue(recovered["result"]["ready"], recovered["result"])
        self.assertNotIn("codex r1", recovered["calls"])
        self.assertNotIn("read bots", recovered["calls"])
        self.assertIn("check CI", recovered["calls"])

        pend_ctx = {"__typename": "CheckRun", "id": "C2", "name": "slow-e2e", "status": "IN_PROGRESS",
                    "conclusion": None, "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
        pending = self.run_workflow([[]], contexts=[CODERABBIT, pend_ctx])
        self.assertTrue(pending["result"]["ready"], pending["result"])
        self.assertIn("Pending required checks", pending["result"]["review"])
        self.assertIn("slow-e2e", pending["result"]["review"])

        # Truncated contexts (>100) trigger paginated check CI and catch a failure on page 2.
        (self.fake / "n").unlink(missing_ok=True)
        page1 = self.snapshot([], [CODERABBIT])
        page2 = self.snapshot([], [fail_ctx])
        (self.fake / "q2.json").write_text(page1 + page2)
        paginated = self.run_workflow([[]], more_contexts=True)
        self.assertIn("check CI", paginated["calls"])
        self.assertFalse(paginated["result"]["ready"])
        self.assertIn("unit-tests", paginated["result"]["handBack"])

    def test_bot_fix_ci_check_does_not_reuse_stale_commit_results(self) -> None:
        sleep_bin = self.tmp / "cisleep"
        sleep_bin.mkdir()
        (sleep_bin / "sleep").write_text('#!/bin/sh\nexit 0\n')
        (sleep_bin / "sleep").chmod(0o755)
        path = f"{sleep_bin}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}"
        stale = self.snapshot([], [CODERABBIT])
        for n in (2, 3, 4):
            (self.fake / f"q{n}.json").write_text(stale)
        out = self.run_workflow([[thread(1, "**Fix**")]], path=path, replyBots=True,
                                fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t")]}})
        self.assertIn("check CI", out["calls"])
        self.assertFalse(out["result"]["ready"])
        self.assertIn("could not confirm CI status", out["result"]["handBack"])
        self.assertTrue(out["result"].get("resume"))
        self.assertEqual(len(self.mutations()), 1)

        # Resume after bot replies already resolved the threads: must jump to check CI without repeating bot replies.
        for n in (2, 3, 4):
            (self.fake / f"q{n}.json").unlink(missing_ok=True)
        (self.fake / "n").unlink(missing_ok=True)
        resumed = self.run_workflow([[]], path=path, replyBots=True, body=(self.fake / "body.md").read_text())
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("read bots", resumed["calls"])
        self.assertNotIn("reply to bot threads", resumed["calls"])
        self.assertIn("check CI", resumed["calls"])
        self.assertEqual(len(self.mutations()), 1)
        self.assertTrue(any(f.startswith("B1 ") for f in resumed["result"]["fixed"]), resumed["result"]["fixed"])
        self.assertIn("Verified " + self.head()[:12], resumed["result"]["review"])
        resumed_handoff = resumed["result"]["handoff"]
        self.assertIn(f"Published bot fixes: `{self.head()}` (verified by closure rbots).", resumed_handoff)
        self.assertIn("| B1 P2 Fix (a.go:11) | Fixed | Workflow evidence:", resumed_handoff)

        # A required check that fails during bot arbitration (without a new commit) is caught by check CI.
        (self.fake / "n").unlink(missing_ok=True)
        pend = {"__typename": "CheckRun", "id": "R1", "name": "ci-check", "status": "IN_PROGRESS",
                "conclusion": None, "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
        fail = {"__typename": "CheckRun", "id": "R1", "name": "ci-check", "status": "COMPLETED",
                "conclusion": "FAILURE", "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
        (self.fake / "q1.json").write_text(self.snapshot([thread(1, "**Check**")], [CODERABBIT, pend]))
        (self.fake / "q2.json").write_text(self.snapshot([thread(1, "**Check**")], [CODERABBIT, fail]))
        late_fail = self.run_workflow([[thread(1, "**Check**")]], path=path,
                                      fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertIn("check CI", late_fail["calls"])
        self.assertFalse(late_fail["result"]["ready"])
        self.assertIn("ci-check", late_fail["result"]["handBack"])

    def test_ci_guards_bound_metadata_handle_zsh_newlines_lagging_commits_and_rr_status_context(self) -> None:
        # 1. 100 failed + 100 pending checks with 65-char names and 20 huge bot notes do not truncate threads or THREADHASH.
        many = [{"__typename": "CheckRun", "id": f"M{i}", "name": f"check-{i:03d}-" + "x" * 55,
                 "status": "COMPLETED", "conclusion": "FAILURE", "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
                for i in range(100)] + [
               {"__typename": "CheckRun", "id": f"P{i}", "name": f"pend-{i:03d}-" + "y" * 55,
                "status": "IN_PROGRESS", "conclusion": None, "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
                for i in range(100)]
        huge_bots = [{**CODERABBIT, "context": f"bot-{i:02d}-" + "b" * 60, "description": "Rate limit exceeded: " + "z" * 500}
                     for i in range(20)]
        bounded = self.run_workflow([[thread(1, "**Nit**")]], contexts=[*huge_bots, *many],
                                    fixers={"bot fixer": {"dispositions": [disp("B1", "rejected")]}})
        self.assertFalse(bounded["result"]["ready"])
        self.assertIn("and 92 more", bounded["result"]["handBack"])

        # 1b. Ordinary required check missing startedAt still sorts by completedAt above an older success.
        old_ok = {"__typename": "CheckRun", "id": "OK1", "name": "lint", "status": "COMPLETED",
                  "conclusion": "SUCCESS", "isRequired": True, "startedAt": "2026-12-16T01:00:00Z", "completedAt": "2026-12-16T01:00:05Z"}
        new_fail_no_start = {"__typename": "CheckRun", "id": "FL1", "name": "lint", "status": "COMPLETED",
                             "conclusion": "FAILURE", "isRequired": True, "startedAt": None, "completedAt": "2026-12-16T01:00:10Z"}
        req_ts = self.run_workflow([[]], contexts=[CODERABBIT, old_ok, new_fail_no_start])
        self.assertFalse(req_ts["result"]["ready"])
        self.assertIn("lint", req_ts["result"]["handBack"])

        # 2. Required StatusContext named "Review record" that failed is not hidden by a passing CheckRun named "Review record".
        rr_status_fail = {"__typename": "StatusContext", "id": "RS1", "context": "Review record", "state": "FAILURE",
                          "isRequired": True, "createdAt": "2026-12-16T01:00:00Z"}
        rr_check_pass = {"__typename": "CheckRun", "id": "RC1", "name": "Review record", "status": "COMPLETED",
                         "conclusion": "SUCCESS", "isRequired": True, "startedAt": "2099-01-01T00:00:00Z"}
        rr_ctx = self.run_workflow([[]], contexts=[CODERABBIT, rr_status_fail, rr_check_pass])
        self.assertFalse(rr_ctx["result"]["ready"])
        self.assertIn("required check(s) failed", rr_ctx["result"]["handBack"])
        self.assertIn("Review record", rr_ctx["result"]["handBack"])

        # 3. Multiline check name in zsh does not break CISTATE or silently pass.
        if shutil.which("zsh"):
            ml = {"__typename": "CheckRun", "id": "ML1", "name": "build\nmatrix", "status": "COMPLETED",
                  "conclusion": "FAILURE", "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
            zsh_out = self.run_workflow([[]], contexts=[CODERABBIT, ml], zsh=True)
            self.assertFalse(zsh_out["result"]["ready"])
            self.assertIn("build matrix", zsh_out["result"]["handBack"])

        # 4. Lagging commits connection (headRefOid matches, but commits.nodes only has older commit) retries instead of assuming empty CI.
        sleep_bin = self.tmp / "lagsleep"
        sleep_bin.mkdir()
        (sleep_bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
        (sleep_bin / "sleep").chmod(0o755)
        path = f"{sleep_bin}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}"
        lagging = json.dumps({"data": {"node": {"headRefOid": self.head(), "commits": {"nodes": [
            {"commit": {"oid": "b" * 40, "statusCheckRollup": {"contexts": {"nodes": []}}}}
        ]}, "reviewThreads": {"nodes": []}}}})
        (self.fake / "n").unlink(missing_ok=True)
        for n in (1, 2, 3):
            (self.fake / f"q{n}.json").write_text(lagging)
        lag_out = self.run_workflow([[]], path=path)
        self.assertFalse(lag_out["result"]["ready"])
        self.assertIn("bot read failed", lag_out["result"]["handBack"])
        self.assertTrue(lag_out["result"].get("resume"))

    def test_review_record_check_waits_for_post_edit_pass_and_blocks_failure_or_pending(self) -> None:
        sleep_bin = self.tmp / "rrsleep"
        sleep_bin.mkdir()
        (sleep_bin / "sleep").write_text('#!/bin/sh\necho "$1" >> "$FAKE/rrsleeps"\n')
        (sleep_bin / "sleep").chmod(0o755)
        path = f"{sleep_bin}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}"

        rr_stale = {"__typename": "CheckRun", "id": "RR1", "name": "review / Review record", "status": "COMPLETED",
                    "conclusion": "FAILURE", "isRequired": True, "startedAt": "2020-01-01T00:00:00Z", "completedAt": "2020-01-01T00:00:05Z"}
        # Unseen pre-edit run that started before the edit and completed late, while a newer post-edit run is still pending.
        rr_unseen_old_pass = {"__typename": "CheckRun", "id": "RR_OLD", "name": "review / Review record", "status": "COMPLETED",
                              "conclusion": "SUCCESS", "isRequired": True, "startedAt": "2020-01-01T00:00:01Z", "completedAt": "2099-01-01T00:00:10Z"}
        rr_pass = {"__typename": "CheckRun", "id": "RR2", "name": "review / Review record", "status": "COMPLETED",
                   "conclusion": "SUCCESS", "isRequired": True, "startedAt": "2099-01-01T00:00:05Z", "completedAt": "2099-01-01T00:00:10Z"}
        rr_fail = {"__typename": "CheckRun", "id": "RR2", "name": "review / Review record", "status": "COMPLETED",
                   "conclusion": "FAILURE", "isRequired": True, "startedAt": "2099-01-01T00:00:05Z", "completedAt": "2099-01-01T00:00:10Z"}
        rr_pend = {"__typename": "CheckRun", "id": "RR2", "name": "review / Review record", "status": "IN_PROGRESS",
                   "conclusion": None, "isRequired": True, "startedAt": "2099-01-01T00:00:05Z"}

        (self.fake / "q1.json").write_text(self.snapshot([], [CODERABBIT, rr_stale]))
        (self.fake / "q2.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_unseen_old_pass, rr_pend]))
        (self.fake / "q3.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_unseen_old_pass, rr_pass]))
        ok = self.run_workflow([[]], path=path)
        self.assertTrue(ok["result"]["ready"], ok["result"])
        self.assertIn("check review record", ok["calls"])
        self.assertEqual(self.polls(), 3)
        self.assertIn(f"Clean head: {self.head()} from ", (self.fake / "body.md").read_text())
        self.assertIn(f"Review record on `{self.head()}`: passed.", ok["result"]["handoff"])
        self.assertIn("Ready from workflow review.", ok["result"]["handoff"])

        for f in ("n", "q1.json", "q2.json", "q3.json"):
            (self.fake / f).unlink(missing_ok=True)
        (self.fake / "q1.json").write_text(self.snapshot([], [CODERABBIT, rr_stale]))
        (self.fake / "q2.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_fail]))
        bad = self.run_workflow([[]], path=path)
        self.assertFalse(bad["result"]["ready"])
        self.assertIn("Review record check failed", bad["result"]["handBack"])
        self.assertIn(f"Review record on `{self.head()}`: failed.", bad["result"]["handoff"])
        self.assertNotIn("Ready from workflow review.", bad["result"]["handoff"])
        self.assertIn("Review record check failed", bad["result"]["handoff"])

        for f in ("n", "q1.json", "q2.json", "q3.json"):
            (self.fake / f).unlink(missing_ok=True)
        (self.fake / "q1.json").write_text(self.snapshot([], [CODERABBIT, rr_stale]))
        stuck = self.run_workflow([[]], contexts=[CODERABBIT, rr_stale, rr_unseen_old_pass, rr_pend], path=path)
        self.assertFalse(stuck["result"]["ready"])
        self.assertIn("Review record check is still pending", stuck["result"]["handBack"])
        self.assertIn(f"Clean head: {self.head()} from ", (self.fake / "body.md").read_text())
        self.assertIn(f"Review record on `{self.head()}`: still pending.", stuck["result"]["handoff"])
        self.assertNotIn("Ready from workflow review.", stuck["result"]["handoff"])

        # A CheckRun missing startedAt with only completedAt cannot pass; a queued run with empty startedAt or
        # a second Review record app without a post-edit pass keeps the check pending.
        rr_no_start_pass = {"__typename": "CheckRun", "id": "RR_NS", "name": "review / Review record", "status": "COMPLETED",
                            "conclusion": "SUCCESS", "isRequired": True, "startedAt": None, "completedAt": "2099-01-01T00:00:10Z"}
        rr_queued = {"__typename": "CheckRun", "id": "RR_Q", "name": "review / Review record", "status": "QUEUED",
                     "conclusion": None, "isRequired": True, "startedAt": None}
        rr_app_b_old_fail = {"__typename": "CheckRun", "id": "RR_B1", "name": "Review record", "status": "COMPLETED",
                             "conclusion": "FAILURE", "isRequired": True, "startedAt": "2020-01-01T00:00:00Z",
                             "checkSuite": {"app": {"slug": "other-app"}}}
        for case_ctxs in ([CODERABBIT, rr_stale, rr_no_start_pass],
                          [CODERABBIT, rr_stale, rr_pass, rr_queued],
                          [CODERABBIT, rr_stale, rr_app_b_old_fail, rr_pass]):
            for f in ("n", "q1.json", "q2.json", "q3.json"):
                (self.fake / f).unlink(missing_ok=True)
            (self.fake / "q1.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_app_b_old_fail]))
            res = self.run_workflow([[]], contexts=case_ctxs, path=path)
            self.assertFalse(res["result"]["ready"], case_ctxs)
            self.assertIn("Review record check is still pending", res["result"]["handBack"])

        # If the check review record shell agent crashes/returns null, Clean head must stay intact on the PR body.
        for f in ("n", "q1.json", "q2.json", "q3.json"):
            (self.fake / f).unlink(missing_ok=True)
        (self.fake / "q1.json").write_text(self.snapshot([], [CODERABBIT, rr_stale]))
        crashed = self.run_workflow([[]], nulls=["check review record"], path=path)
        self.assertFalse(crashed["result"]["ready"])
        self.assertIn("could not confirm Review record check", crashed["result"]["handBack"])
        self.assertEqual(crashed["calls"].count("write PR body"), 1)
        self.assertIn(f"Clean head: {self.head()} from ", (self.fake / "body.md").read_text())
        self.assertIn(f"Review record on `{self.head()}`: could not confirm.", crashed["result"]["handoff"])
        self.assertNotIn("Ready from workflow review.", crashed["result"]["handoff"])

        # A required check that transitions from pending to failed during Review record polling must not appear as pending too.
        req_pend = {"__typename": "CheckRun", "id": "U1", "name": "unit-tests", "status": "IN_PROGRESS",
                    "conclusion": None, "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
        req_fail = {"__typename": "CheckRun", "id": "U1", "name": "unit-tests", "status": "COMPLETED",
                    "conclusion": "FAILURE", "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
        for f in ("n", "q1.json", "q2.json", "q3.json"):
            (self.fake / f).unlink(missing_ok=True)
        (self.fake / "q1.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, req_pend]))
        (self.fake / "q2.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_pass, req_fail]))
        flipped = self.run_workflow([[]], path=path)
        self.assertFalse(flipped["result"]["ready"])
        self.assertIn("Required checks failed", flipped["result"]["handoff"])
        self.assertIn("unit-tests", flipped["result"]["handoff"])
        self.assertNotIn("Pending required checks", flipped["result"]["handoff"])

    def test_record_poll_uses_conditional_rest_and_handles_pagination_moves_and_retry(self) -> None:
        sleep_bin = self.tmp / "rrsleep2"
        sleep_bin.mkdir()
        (sleep_bin / "sleep").write_text('#!/bin/sh\necho "$1" >> "$FAKE/rrsleeps"\n')
        (sleep_bin / "sleep").chmod(0o755)
        path = f"{sleep_bin}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}"

        rr_stale = {"__typename": "CheckRun", "id": "RR1", "name": "review / Review record", "status": "COMPLETED",
                    "conclusion": "FAILURE", "isRequired": True, "startedAt": "2020-01-01T00:00:00Z", "completedAt": "2020-01-01T00:00:05Z"}
        rr_pend = {"__typename": "CheckRun", "id": "RR2", "name": "review / Review record", "status": "IN_PROGRESS",
                   "conclusion": None, "isRequired": True, "startedAt": "2099-01-01T00:00:05Z"}
        rr_pass = {"__typename": "CheckRun", "id": "RR2", "name": "review / Review record", "status": "COMPLETED",
                   "conclusion": "SUCCESS", "isRequired": True, "startedAt": "2099-01-01T00:00:05Z", "completedAt": "2099-01-01T00:00:10Z"}

        def reset_fake() -> None:
            for f in ("n", "q1.json", "q2.json", "q3.json", "q4.json", "rrsleeps", "etag.count"):
                (self.fake / f).unlink(missing_ok=True)
            (self.fake / "q1.json").write_text(self.snapshot([], [CODERABBIT, rr_stale]))

        # 1. Unchanged 304s skip intermediate GraphQL snapshots while keeping first and final forced queries.
        reset_fake()
        (self.fake / "etag.sh").write_text("""#!/bin/sh
inm=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-H" ]; then inm="$a"; fi
  prev="$a"
done
if [ "$inm" = 'If-None-Match: "v1"' ]; then
  printf 'HTTP/2.0 304 Not Modified\\r\\nEtag: "v1"\\r\\n\\r\\n'
  exit 1
fi
printf 'HTTP/2.0 200 OK\\r\\nEtag: "v1"\\r\\n\\r\\n{}'
""")
        stuck = self.run_workflow([[]], contexts=[CODERABBIT, rr_stale, rr_pend], path=path)
        self.assertFalse(stuck["result"]["ready"])
        self.assertIn("Review record check is still pending", stuck["result"]["handBack"])
        # 1 bot read + 1 initial record snapshot + 1 final forced record snapshot = 3 GraphQL calls (not 10).
        self.assertEqual(self.polls(), 3)

        # 2. A paginated check-runs response (Link: rel="next") must not suppress GraphQL even on 304.
        reset_fake()
        (self.fake / "q2.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_pend]))
        (self.fake / "q3.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_pass]))
        (self.fake / "etag.sh").write_text("""#!/bin/sh
inm=""; prev=""; p=""
for a in "$@"; do
  if [ "$prev" = "-H" ]; then inm="$a"; fi
  prev="$a"; p="$a"
done
if [ "$inm" = 'If-None-Match: "v1"' ]; then
  printf 'HTTP/2.0 304 Not Modified\\r\\nEtag: "v1"\\r\\n\\r\\n'
  exit 1
fi
case "$p" in
  *check-runs*) printf 'HTTP/2.0 200 OK\\r\\nEtag: "v1"\\r\\nLink: <https://api.github.com/next>; rel="next"\\r\\n\\r\\n{}' ;;
  *) printf 'HTTP/2.0 200 OK\\r\\nEtag: "v1"\\r\\n\\r\\n{}' ;;
esac
""")
        paginated = self.run_workflow([[]], path=path)
        self.assertTrue(paginated["result"]["ready"], paginated["result"])
        self.assertEqual(self.polls(), 3)
        self.assertEqual(len((self.fake / "rrsleeps").read_text().splitlines()), 1)

        # 3. PR endpoint ETag change breaks 304 so MOVED is detected immediately instead of on attempt 9.
        reset_fake()
        (self.fake / "q2.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_pend]))
        moved_snap = json.loads(self.snapshot([], [CODERABBIT, rr_stale, rr_pend]))
        moved_snap["data"]["node"]["headRefOid"] = "b" * 40
        (self.fake / "q3.json").write_text(json.dumps(moved_snap))
        (self.fake / "etag.sh").write_text("""#!/bin/sh
inm=""; prev=""; p=""
for a in "$@"; do
  if [ "$prev" = "-H" ]; then inm="$a"; fi
  prev="$a"; p="$a"
done
case "$p" in
  */pulls/*)
    c=$(( $(cat "$FAKE/etag.count" 2>/dev/null || echo 0) + 1 ))
    echo "$c" > "$FAKE/etag.count"
    if [ "$c" -ge 2 ]; then
      printf 'HTTP/2.0 200 OK\\r\\nEtag: "v2"\\r\\n\\r\\n{}'
      exit 0
    fi ;;
esac
if [ "$inm" = 'If-None-Match: "v1"' ]; then
  printf 'HTTP/2.0 304 Not Modified\\r\\nEtag: "v1"\\r\\n\\r\\n'
  exit 1
fi
printf 'HTTP/2.0 200 OK\\r\\nEtag: "v1"\\r\\n\\r\\n{}'
""")
        moved = self.run_workflow([[]], path=path)
        self.assertFalse(moved["result"]["ready"])
        self.assertIn("PR head or base moved", moved["result"]["handBack"])
        self.assertEqual(self.polls(), 3)
        self.assertEqual(len((self.fake / "rrsleeps").read_text().splitlines()), 1)

        # 4. A transient GraphQL failure after a changed ETag still retries on the next poll despite 304s.
        reset_fake()
        (self.fake / "q2.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_pend]))
        (self.fake / "q3.json").write_text("")  # fails snapshot
        (self.fake / "q4.json").write_text(self.snapshot([], [CODERABBIT, rr_stale, rr_pass]))
        (self.fake / "etag.sh").write_text("""#!/bin/sh
inm=""; prev=""; p=""
for a in "$@"; do
  if [ "$prev" = "-H" ]; then inm="$a"; fi
  prev="$a"; p="$a"
done
case "$p" in
  *check-runs*)
    c=$(( $(cat "$FAKE/etag.count" 2>/dev/null || echo 0) + 1 ))
    echo "$c" > "$FAKE/etag.count"
    if [ "$c" -eq 2 ]; then
      printf 'HTTP/2.0 200 OK\\r\\nEtag: "v2"\\r\\n\\r\\n{}'
      exit 0
    fi
    if [ "$inm" = 'If-None-Match: "v2"' ]; then
      printf 'HTTP/2.0 304 Not Modified\\r\\nEtag: "v2"\\r\\n\\r\\n'
      exit 1
    fi ;;
esac
if [ "$inm" = 'If-None-Match: "v1"' ]; then
  printf 'HTTP/2.0 304 Not Modified\\r\\nEtag: "v1"\\r\\n\\r\\n'
  exit 1
fi
printf 'HTTP/2.0 200 OK\\r\\nEtag: "v1"\\r\\n\\r\\n{}'
""")
        recovered = self.run_workflow([[]], path=path)
        self.assertTrue(recovered["result"]["ready"], recovered["result"])
        self.assertEqual(self.polls(), 4)
        self.assertEqual(len((self.fake / "rrsleeps").read_text().splitlines()), 2)
        (self.fake / "etag.sh").unlink(missing_ok=True)

    def test_handoff_renders_dispositions_escapes_prior_repeats_and_deep_failure(self) -> None:
        draft = self.head()
        prior_body = (
            "<!-- converge-pr:review:start -->\n"
            "### Review\n\n"
            "- [P1] [correctness] loses the edit (a.go:4)\n"
            "Rounds used: 0 of 1. Handed back: failed: earlier\n"
            "Clean head: none yet\n"
            "<!-- converge-pr:review:end -->\n"
        )
        # Failed primary review still surfaces loaded prior P0/P1 findings instead of "No findings recorded."
        failed_primary = self.run_workflow([[]], body=prior_body, gate="false")
        self.assertFalse(failed_primary["result"]["ready"])
        self.assertIn("| R1 P1 [correctness] loses the edit (a.go:4) (prior review) | Open | Workflow evidence: Unresolved prior P0/P1 finding. |", failed_primary["result"]["handoff"])
        self.assertNotIn("No findings recorded.", failed_primary["result"]["handoff"])

        pend = {"__typename": "CheckRun", "id": "P1", "name": "slow-e2e", "status": "IN_PROGRESS",
                "conclusion": None, "isRequired": True, "startedAt": "2026-12-16T01:00:00Z"}
        c_bug = {"severity": "P1", "correctness": True, "file": "a.go", "line": 4, "title": "loses the edit", "scenario": "edit"}
        d_dup = {"severity": "P1", "correctness": True, "file": "a.go", "line": 4, "title": "loses the edit", "scenario": "second caller"}
        d_rej = {"severity": "P1", "correctness": True, "file": "a.go", "line": 9, "title": "false alarm", "scenario": "never"}
        d_nit = {"severity": "P3", "correctness": False, "file": "my_file.go", "line": 0, "title": "![trace](https://example.org/trace) _em_ **b** | `x` <tag>", "scenario": "style"}
        out = self.run_workflow(
            [[]], body=prior_body, contexts=[CODERABBIT, pend],
            codex={"1": [c_bug]}, deep={"1": [d_dup, d_rej, d_nit]},
            fixers={"fixer r1": {"commit": True, "dispositions": [
                disp("C1.1", "fixed", test="go test"),
                disp("D1.1", "fixed", test="go test 2"),
                disp("D1.2", "rejected"),
            ]}},
        )
        r = out["result"]
        self.assertTrue(r["ready"], r)
        h = r["handoff"]
        self.assertIn(f"Primary review: Codex at `{draft}`, 1 finding(s).", h)
        self.assertIn(f"Extra review: Opus at `{draft}`, 3 finding(s).", h)
        self.assertIn(f"Published round 1 fixes: `{self.head()}` (verified by closure r1).", h)
        self.assertIn(f"Pending required checks on `{self.head()}`: slow-e2e.", h)
        self.assertIn("| C1.1 P1 [correctness] loses the edit (a.go:4) | Fixed (reported again) | Workflow evidence: ok (test: go test) |", h)
        self.assertIn("| D1.1 P1 [correctness] loses the edit (a.go:4) | Fixed | Workflow evidence: ok (test: go test 2) |", h)
        self.assertIn("| D1.2 P1 [correctness] false alarm (a.go:9) | Rejected | Workflow evidence: rejected D1.2 (arbiter agreed: ok) |", h)
        self.assertIn("| D1.3 P3 !&#91;trace&#93;(https://example.org/trace) &#95;em&#95; &#42;&#42;b&#42;&#42; &#124; &#96;x&#96; &lt;tag&gt; (my_file.go) | Follow-up | Workflow evidence: Advisory finding; not required to fix. |", h)

        # Interrupted deep review preserves primary findings and surfaces Resume token + incomplete extra review.
        self.size_repo()
        interrupted = self.run_workflow([[]], base="base", deepReview=True, codex={"1": [c_bug]}, nulls=["deep review r1"])
        ir = interrupted["result"]
        self.assertFalse(ir["ready"])
        ih = ir["handoff"]
        self.assertIn("Extra review: Opus did not complete.", ih)
        self.assertIn(f"Resume token: `{ir['resume']}`", ih)
        self.assertIn("| C1.1 P1 [correctness] loses the edit (a.go:4) | Open | Still unresolved. |", ih)
        self.assertNotIn("Ready from workflow review.", ih)

        # Pre-upgrade schema v1/v2 checkpoint is rejected cleanly instead of resuming without handoff rows.
        cp = Path(self.git("rev-parse", "--absolute-git-dir").strip()) / "converge-interrupted.json"
        state = json.loads(cp.read_text())
        ident = json.loads(state["identity"])
        self.assertEqual(ident[0], 8)
        ident[0] = 2
        state["identity"] = json.dumps(ident)
        cp.write_text(json.dumps(state))
        digest = self.git("hash-object", str(cp)).strip()
        old_body = (self.fake / "body.md").read_text().replace(ir["resume"], digest)
        legacy = self.run_workflow([[]], base="base", deepReview=True, body=old_body)
        self.assertFalse(legacy["result"]["ready"])
        self.assertIn("same worktree, head, base", legacy["result"]["handBack"])

    def test_bounded_repair_recovers_from_closure_gate_and_claim_mismatch(self) -> None:
        self.size_repo()
        draft = self.head()
        bug1 = {"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "flag bug", "scenario": "s"}
        bug2 = {"correctness": True, "severity": "P1", "file": "a.go", "line": 2, "title": "other bug", "scenario": "s"}
        d_both = [disp("C1.1", "fixed", test="t1"), disp("C1.2", "fixed", test="t2")]
        # 1) Attempt 1 fails closure (e.g. P2 boolean flag); Attempt 2 fixes it and closure verifies full cumulative diff.
        out = self.run_workflow(
            [[]], base="base", codex={"1": [bug1, bug2]},
            fixers={"fixer r1": {"commit": True, "grow": 1, "dispositions": d_both},
                    "fixer r1 repair": {"commit": True, "grow": 2, "dispositions": d_both}},
            closures={
                "closure r1": {"preserved": True, "evidence": ["checked"], "results": [
                    {"id": "C1.1", "closed": False, "reason": "boolean flag violates P2 rule"},
                    {"id": "C1.2", "closed": True, "reason": "ok"},
                ]},
                "closure r1 repair": {"preserved": True, "evidence": ["checked"], "results": [
                    {"id": "C1.1", "closed": True, "reason": "fixed without flag"},
                    {"id": "C1.2", "closed": True, "reason": "still ok"},
                ]},
            },
        )
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn("boolean flag violates P2 rule", out["prompts"]["fixer r1 repair"])
        self.assertIn(f"git diff {draft}..", out["prompts"]["closure r1 repair"])
        self.assertIn("verified by closure r1 repair", out["result"]["handoff"])
        self.assertEqual(self.head("work"), self.head())
        # 2) Repair that breaks a previously verified claim is rejected and not published.
        self.git("reset", "--hard", draft)
        self.git("branch", "-f", "work", draft)
        reg = self.run_workflow(
            [[]], base="base", codex={"1": [bug1, bug2]},
            fixers={"fixer r1": {"commit": True, "grow": 1, "dispositions": d_both},
                    "fixer r1 repair": {"commit": True, "grow": 2, "dispositions": d_both}},
            closures={
                "closure r1": {"preserved": True, "evidence": ["checked"], "results": [
                    {"id": "C1.1", "closed": False, "reason": "flag"},
                    {"id": "C1.2", "closed": True, "reason": "ok"},
                ]},
                "closure r1 repair": {"preserved": True, "evidence": ["checked"], "results": [
                    {"id": "C1.1", "closed": True, "reason": "ok"},
                    {"id": "C1.2", "closed": False, "reason": "repair broke C1.2"},
                ]},
            },
        )
        self.assertFalse(reg["result"]["ready"])
        self.assertEqual(self.head("work"), draft)
        self.assertIn("repair broke C1.2", reg["result"]["handoff"])
        # 3) Repair producing an identical candidate tree stops early without calling closure again.
        self.git("reset", "--hard", draft)
        self.git("branch", "-f", "work", draft)
        same_tree = self.run_workflow(
            [[]], base="base", codex={"1": [bug1]},
            fixers={"fixer r1": {"commit": True, "grow": 1, "dispositions": [disp("C1.1", "fixed", test="t1")]},
                    "fixer r1 repair": {"emptyCommit": True, "dispositions": [disp("C1.1", "fixed", test="t1")]}},
            closures={"closure r1": {"preserved": True, "evidence": ["checked"], "results": [
                {"id": "C1.1", "closed": False, "reason": "still broken"},
            ]}},
        )
        self.assertFalse(same_tree["result"]["ready"])
        self.assertNotIn("closure r1 repair", same_tree["calls"])
        self.assertIn("candidate tree unchanged", same_tree["result"]["handBack"])
        self.assertIn("Verification failed: still broken", same_tree["result"]["handoff"])
        # 4) Claim/commit mismatch on attempt 1 reconciles cleanly on attempt 2.
        self.git("reset", "--hard", draft)
        self.git("branch", "-f", "work", draft)
        reconciled = self.run_workflow(
            [[]], base="base", codex={"1": [bug1]},
            fixers={"fixer r1": {"commit": True, "grow": 1, "dispositions": [disp("C1.1", "rejected")]},
                    "fixer r1 repair": {"dispositions": [disp("C1.1", "fixed", test="t1")]}},
        )
        self.assertTrue(reconciled["result"]["ready"], reconciled["result"])
        self.assertIn("closure r1 repair", reconciled["calls"])
        # 5) Gate failure on attempt 1 recovers on attempt 2.
        self.git("reset", "--hard", draft)
        self.git("branch", "-f", "work", draft)
        gate_ok = self.run_workflow(
            [[]], base="base", codex={"1": [bug1]}, gate='test "$(git log -1 --format=%s)" != broken-gate',
            fixers={"fixer r1": {"commit": True, "msg": "broken-gate", "grow": 1, "dispositions": [disp("C1.1", "fixed", test="t1")]},
                    "fixer r1 repair": {"commit": True, "msg": "fixed-gate", "grow": 2, "dispositions": [disp("C1.1", "fixed", test="t1")]}},
        )
        self.assertTrue(gate_ok["result"]["ready"], gate_ok["result"])
        self.assertIn("failed the gate", gate_ok["prompts"]["fixer r1 repair"])

    def test_blank_preservation_failure_blocks_publication(self) -> None:
        draft = self.head()
        fx = {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t")]}
        failed = {"preserved": False, "results": []}
        out = self.run_workflow(
            [[]], codex={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
            fixers={"fixer r1": fx, "fixer r1 repair": fx},
            closures={"closure r1": {**failed, "evidence": []}, "closure r1 repair": {**failed, "evidence": ["  "]}},
        )
        self.assertIn("closure r1 repair", out["calls"])
        self.assertFalse(out["result"]["ready"])
        self.assertIn("did not preserve", out["result"]["handBack"])
        self.assertNotIn("publish 1", out["calls"])
        self.assertEqual(self.head("work"), draft)

    def test_bot_repair_resume_keeps_correctness_for_arbitration(self) -> None:
        threads = [[thread(1, "_Major_ **Race**"), thread(2, "**Other**")]]
        stands = {"verdict": "finding-stands", "reason": "still broken"}
        first = self.run_workflow(
            threads, arbiter=stands, nulls=["arbiter B1 repair"],
            fixers={"bot fixer": {"dispositions": [disp("B1", "rejected", correctness=True), disp("B2", "rejected")]},
                    "bot fixer repair": {"commit": True, "dispositions": [disp("B1", "rejected"), disp("B2", "fixed", test="t")]}},
        )
        self.assertIn("arbiter B1", first["calls"])
        self.assertTrue(first["result"]["resume"])
        resumed = self.run_workflow(threads, body=(self.fake / "body.md").read_text(), arbiter=stands)
        self.assertIn("arbiter B1 repair", resumed["calls"])
        self.assertFalse(resumed["result"]["ready"])
        self.assertNotIn("publish bots", resumed["calls"])
        self.assertTrue(next(f for f in resumed["result"]["open"] if f["id"] == "B1")["correctness"])

    def test_repair_cannot_dismiss_a_failed_bot_fix_without_arbitration(self) -> None:
        threads = [[thread(1, "**Race**"), thread(2, "**Other**")]]
        first = self.run_workflow(
            threads, nulls=["bot fixer repair"],
            fixers={"bot fixer": {"commit": True, "dispositions": [disp("B1", "fixed", test="t"), disp("B2", "rejected")]}},
            closures={"closure rbots": {"preserved": True, "evidence": ["checked"], "results": [
                {"id": "B1", "closed": False, "reason": "still broken"},
            ]}},
        )
        self.assertTrue(first["result"]["resume"])
        resumed = self.run_workflow(
            threads, body=(self.fake / "body.md").read_text(),
            fixers={"bot fixer repair": {"commit": True, "dispositions": [disp("B1", "rejected"), disp("B2", "fixed", test="t")]}},
            arbiter={"verdict": "finding-stands", "reason": "still broken"},
        )
        self.assertIn("arbiter B1 repair", resumed["calls"])
        self.assertNotIn("publish bots", resumed["calls"])
        self.assertFalse(resumed["result"]["ready"])

    def test_interrupted_repair_resumes_at_actual_commit(self) -> None:
        for bots in (False, True):
            with self.subTest(bots=bots):
                threads = [[thread(1, "**Race**")]] if bots else [[]]
                label, finding = ("bot fixer", "B1") if bots else ("fixer r1", "C1.1")
                fixes = [disp(finding, "fixed", test="t")]
                draft = self.head()
                first = self.run_workflow(
                    threads, nulls=[label + " repair"],
                    codex={} if bots else {"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
                    fixers={label: {"commit": True, "head": draft if bots else "", "dispositions": fixes}},
                )
                self.assertTrue(first["result"]["resume"])
                candidate = self.head()
                self.assertNotEqual(candidate, draft)
                resumed = self.run_workflow(threads, body=(self.fake / "body.md").read_text(),
                                            fixers={label + " repair": {"dispositions": fixes}})
                self.assertTrue(resumed["result"]["ready"], resumed["result"])
                self.assertNotIn(label, resumed["calls"])
                self.assertIn(label + " repair", resumed["calls"])
                self.assertEqual(self.head("work"), candidate)

    def test_unavailable_reconciliation_resumes_without_republishing(self) -> None:
        wrap = self.bin / "git"
        wrap.write_text(f"""#!/bin/sh
if [ "$1" = push ]; then
  {shutil.which("git")} "$@" || exit 1
  touch "$FAKE/offline"
  exit 1
fi
if [ "$1" = ls-remote ] && [ -f "$FAKE/offline" ]; then exit 1; fi
exec {shutil.which("git")} "$@"
""")
        wrap.chmod(0o755)
        first = self.run_workflow(
            [[]], codex={"1": [{"severity": "P1", "file": "a.go", "title": "bug", "scenario": "s"}]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t")]}},
        )
        self.assertIn("reconcile publish 1", first["calls"])
        self.assertNotIn("publish 1 retry", first["calls"])
        self.assertFalse(first["result"]["ready"])
        self.assertTrue(first["result"]["resume"])
        wrap.unlink()
        resumed = self.run_workflow([[]], body=(self.fake / "body.md").read_text())
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertFalse({"publish 1", "fixer r1", "closure r1"}.intersection(resumed["calls"]))
        self.assertEqual(self.head("work"), self.head())

    def test_interrupted_second_closure_resumes_directly_at_repair(self) -> None:
        self.size_repo()
        bug = {"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}
        fx = {"fixer r1": {"commit": True, "grow": 1, "dispositions": [disp("C1.1", "fixed", test="t")]},
              "fixer r1 repair": {"commit": True, "grow": 2, "dispositions": [disp("C1.1", "fixed", test="t")]}}
        first = self.run_workflow(
            [[]], base="base", codex={"1": [bug]}, fixers=fx,
            closures={"closure r1": {"preserved": True, "evidence": ["checked"], "results": [{"id": "C1.1", "closed": False, "reason": "incomplete"}]}},
            nulls=["closure r1 repair"],
        )
        self.assertFalse(first["result"]["ready"])
        self.assertTrue(first["result"]["resume"])
        resumed = self.run_workflow([[]], base="base", body=(self.fake / "body.md").read_text())
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("fixer r1", resumed["calls"])
        self.assertNotIn("closure r1", resumed["calls"])
        self.assertIn("closure r1 repair", resumed["calls"])
        self.assertEqual(self.head("work"), self.head())

    def test_transient_publish_failure_reconciles_retries_and_resumes_and_codex_retries_exit_3(self) -> None:
        self.size_repo()
        bug = {"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}
        # 1) codex r1 retries once on transient exit 3 and succeeds.
        retried_codex = self.run_workflow([[]], base="base", codex_fail_once=["codex r1"])
        self.assertTrue(retried_codex["result"]["ready"], retried_codex["result"])
        self.assertEqual(retried_codex["calls"].count("codex r1"), 2)
        # 2) Ambiguous push that actually landed on remote reconciles cleanly without repushing.
        wrap = self.bin / "git"
        wrap.write_text(f"""#!/bin/sh
if [ "$1" = push ] && [ ! -f "$FAKE/push-seen" ]; then
  touch "$FAKE/push-seen"
  {shutil.which("git")} "$@" || exit 1
  exit 1
fi
exec {shutil.which("git")} "$@"
""")
        wrap.chmod(0o755)
        landed = self.run_workflow([[]], base="base", codex={"1": [bug]},
                                   fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t")]}})
        self.assertTrue(landed["result"]["ready"], landed["result"])
        self.assertIn("reconcile publish 1", landed["calls"])
        self.assertNotIn("publish 1 retry", landed["calls"])
        self.assertEqual(self.head("work"), self.head())
        # 3) Transient push failure before remote moved retries once and succeeds.
        self.git("reset", "--hard", "HEAD~1")
        self.git("branch", "-f", "work", self.head())
        (self.fake / "push-seen").unlink()
        wrap.write_text(f"""#!/bin/sh
if [ "$1" = push ] && [ ! -f "$FAKE/push-seen" ]; then
  touch "$FAKE/push-seen"
  echo "transient TLS error" >&2
  exit 1
fi
exec {shutil.which("git")} "$@"
""")
        wrap.chmod(0o755)
        retried_push = self.run_workflow([[]], base="base", codex={"1": [bug]},
                                         fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t")]}})
        self.assertTrue(retried_push["result"]["ready"], retried_push["result"])
        self.assertIn("publish 1 retry", retried_push["calls"])
        self.assertEqual(self.head("work"), self.head())
        # 4) Persistent transient push failure saves a resume token and resumes at publish without rerunning fixer/closure.
        self.git("reset", "--hard", "HEAD~1")
        self.git("branch", "-f", "work", self.head())
        wrap.write_text(f"""#!/bin/sh
if [ "$1" = push ] && [ -f "$FAKE/block-push" ]; then
  echo "network down" >&2
  exit 1
fi
exec {shutil.which("git")} "$@"
""")
        wrap.chmod(0o755)
        (self.fake / "block-push").touch()
        blocked = self.run_workflow([[]], base="base", codex={"1": [bug]},
                                    fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t")]}})
        self.assertFalse(blocked["result"]["ready"])
        self.assertTrue(blocked["result"]["resume"])
        (self.fake / "block-push").unlink()
        resumed = self.run_workflow([[]], base="base", body=(self.fake / "body.md").read_text())
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("fixer r1", resumed["calls"])
        self.assertNotIn("closure r1", resumed["calls"])
        self.assertIn("publish 1", resumed["calls"])
        self.assertEqual(self.head("work"), self.head())

    def test_dirty_gate_does_not_cache_ok_marker(self) -> None:
        self.size_repo()
        git_dir = Path(self.git("rev-parse", "--absolute-git-dir").strip())
        # Gate exits 0 after creating an untracked file: must fail and must NOT touch converge-gate-*.ok.
        r1 = self.run_workflow([[]], base="base", gate="touch dirty.tmp; exit 0")
        self.assertFalse(r1["result"]["ready"])
        self.assertEqual(list(git_dir.glob("converge-gate-*.ok")), [])
        (self.wt / "dirty.tmp").unlink(missing_ok=True)
        # Re-running with a gate that checks it actually executes (not skipped by a stale .ok) must run the gate.
        r2 = self.run_workflow([[]], base="base", gate="touch dirty.tmp; exit 0")
        self.assertFalse(r2["result"]["ready"])
        self.assertTrue((self.wt / "dirty.tmp").exists())
        (self.wt / "dirty.tmp").unlink(missing_ok=True)

    def test_parallel_r1_symmetric_checkpoint_wrong_head_and_native_distinctness(self) -> None:
        self.size_repo()
        # 1) Native Claude mode: if primary review fell back to Claude Opus, extra review must hand back (not accept two Opus reviews).
        same = self.run_workflow([[]], base="base", deepReview=True, reviewer="Claude (Opus, high) (Sol was over its usage limit)")
        self.assertFalse(same["result"]["ready"])
        self.assertIn("distinct second model", same["result"]["handBack"])
        # 1b) Unrecognized reviewer label without structured model fails closed.
        unknown = self.run_workflow([[]], base="base", deepReview=True, reviewer="mystery-reviewer")
        self.assertFalse(unknown["result"]["ready"])
        self.assertIn("distinctness could not be established", unknown["result"]["handBack"])
        # 2) Wrong head from deep review r1 must be rejected and not cached.
        bad = self.run_workflow([[]], base="base", deepReview=True, deep_head="0" * 40)
        self.assertFalse(bad["result"]["ready"])
        self.assertIn("expected", bad["result"]["handBack"])
        # 3) Symmetric checkpoint: deep review r1 succeeds while codex r1 fails; resume reuses deep review r1 and preserves C1 -> D1 order.
        c_bug = {"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "c bug", "scenario": "s"}
        d_bug = {"correctness": True, "severity": "P1", "file": "a.go", "line": 2, "title": "d bug", "scenario": "s"}
        interrupted = self.run_workflow([[]], base="base", deepReview=True, codex_fail=["codex r1"], deep={"1": [d_bug]})
        ir = interrupted["result"]
        self.assertFalse(ir["ready"])
        self.assertEqual(ir["roundsUsed"], 0)
        self.assertTrue(ir["resume"], ir)
        self.assertIn("gate draft", interrupted["calls"])
        self.assertIn("deep review r1", interrupted["calls"])
        resumed = self.run_workflow(
            [[]], base="base", deepReview=True, body=(self.fake / "body.md").read_text(),
            codex={"1": [c_bug]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t1"), disp("D1.1", "fixed", test="t2")]}},
        )
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("deep review r1", resumed["calls"])
        self.assertNotIn("gate draft", resumed["calls"])
        self.assertIn("codex r1", resumed["calls"])
        self.assertIn('"id": "C1.1"', resumed["prompts"]["fixer r1"])
        self.assertIn('"id": "D1.1"', resumed["prompts"]["fixer r1"])
        self.assertLess(resumed["prompts"]["fixer r1"].index('"id": "C1.1"'), resumed["prompts"]["fixer r1"].index('"id": "D1.1"'))

    def test_models_lock_native_run_uses_only_opus(self) -> None:
        self.size_repo()
        (self.bin / "claude").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "claude").chmod(0o755)
        (self.bin / "codex").unlink()
        bug = {"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}
        out = self.run_workflow([[]], base="base", models=["opus"], deepReview=True, reviewer=f"{RISKY['label']} ({RISKY['effort']})",
                                codex={"1": [bug, {**bug, "line": 2, "title": "false alarm"}]},
                                fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t"), disp("C1.2", "rejected")]}})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertLessEqual({"codex r1", "deep review r1", "fixer r1", "closure r1", "arbiter C1.2"}, set(out["calls"]))
        self.assertEqual(set(out["models"].values()), {RISKY["claudeAlias"]})
        self.assertTrue(self.reviews())
        self.assertTrue(all("--models opus" in r and "--opus-first" not in r for r in self.reviews()), self.reviews())
        self.assertIn(f"Model lock ({RISKY['label']}): the extra review is a second run of the same model", (self.fake / "body.md").read_text())

        # Key + exact ID for the same model counts as one model; env-only Opus lock routes subsequent shell steps to Opus;
        # unknown model stops at fetch base without running gate or deep review.
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.git("branch", "-f", "work", "HEAD")
        alias_dup = self.run_workflow([[]], base="base", models=["opus", RISKY["id"]], deepReview=True, reviewer=f"{RISKY['label']} ({RISKY['effort']})")
        self.assertTrue(alias_dup["result"]["ready"], alias_dup["result"])
        self.assertIn(f"Model lock ({RISKY['label']})", (self.fake / "body.md").read_text())
        env_only = self.run_workflow([[]], base="base", allowed="opus", deepReview=True, reviewer=f"{RISKY['label']} ({RISKY['effort']})")
        self.assertTrue(env_only["result"]["ready"], env_only["result"])
        self.assertEqual({v for k, v in env_only["models"].items() if k != "fetch base"}, {RISKY["claudeAlias"]})
        bad_pre = self.run_workflow([[]], base="base", models=["opus", "claude-bogus"], deepReview=True)
        self.assertFalse(bad_pre["result"]["ready"])
        self.assertEqual(bad_pre["calls"], ["fetch base"])
        # Explicit models without sonnet (e.g. opus+astra) must run fetch base on Opus, never Sonnet.
        opus_astra = self.run_workflow([[]], base="base", models=["opus", "astra"], deepReview=False, reviewer=f"{RISKY['label']} ({RISKY['effort']})")
        self.assertTrue(opus_astra["result"]["ready"], opus_astra["result"])
        self.assertEqual(opus_astra["models"]["fetch base"], RISKY["claudeAlias"])
        # Supported native opus+sonnet allowlist runs shell on Sonnet and allows deep review on Opus without hand-back.
        opus_sonnet = self.run_workflow([[]], base="base", models=["opus", "sonnet"], deepReview=True, reviewer=f"{RISKY['label']} ({RISKY['effort']})")
        self.assertTrue(opus_sonnet["result"]["ready"], opus_sonnet["result"])
        self.assertEqual(opus_sonnet["models"]["fetch base"], "sonnet")
        self.assertIn(f"Model lock ({RISKY['label']})", (self.fake / "body.md").read_text())

    def test_models_lock_rejects_invalid_and_incompatible_settings(self) -> None:
        for args, error in (
            ({"models": 123}, "non-empty string or array"),
            ({"models": ""}, "at least one model"),
            ({"models": []}, "at least one model"),
            ({"models": "opus,"}, "no blank entries"),
            ({"models": ["opus", "  "]}, "no blank entries"),
            ({"models": ["sol"]}, "native Claude Code requires Opus"),
            ({"models": ["sonnet"]}, "native Claude Code requires Opus"),
            ({"models": ["opus"], "opusFirst": True}, "opusFirst"),
            ({"profile": 123}, "non-empty models.json profile name"),
            ({"profile": ""}, "non-empty models.json profile name"),
            ({"profile": "   "}, "non-empty models.json profile name"),
        ):
            with self.subTest(args=args):
                out = self.run_workflow([[]], **args)
                self.assertIn(error, out["error"])
                self.assertEqual(out["calls"], [])

    def test_profile_support_in_native_claude_mode(self) -> None:
        self.size_repo()
        (self.bin / "claude").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "claude").chmod(0o755)
        # 1) Unknown profile stops at fetch base without spending a round.
        bad = self.run_workflow([[]], base="base", profile="no-such-profile", deepReview=None)
        self.assertFalse(bad["result"]["ready"])
        self.assertEqual(bad["calls"], ["fetch base"])
        self.assertIn("unknown profile", bad["result"]["handBack"])
        # 2) neon-opus with deep omitted stays single-review (no automatic dual review); explicit deep: true refuses in native mode.
        single_auto = self.run_workflow([[]], base="base", profile="neon-opus", deepReview=None, reviewer=f"{RISKY['label']} ({RISKY['effort']})")
        self.assertTrue(single_auto["result"]["ready"], single_auto["result"])
        self.assertNotIn("deep review r1", single_auto["calls"])
        dual_refused = self.run_workflow([[]], base="base", profile="neon-opus", deepReview=True)
        self.assertFalse(dual_refused["result"]["ready"])
        self.assertEqual(dual_refused["calls"], ["fetch base"])
        self.assertIn("use the Codex/T3 launcher", dual_refused["result"]["handBack"])
        # Same when set via AGENT_WORKFLOWS_PROFILE env var with explicit deep: true.
        env_refused = self.run_workflow([[]], base="base", env_profile="neon-opus", deepReview=True)
        self.assertFalse(env_refused["result"]["ready"])
        self.assertEqual(env_refused["calls"], ["fetch base"])
        self.assertIn("use the Codex/T3 launcher", env_refused["result"]["handBack"])
        # 3) neon-opus with deep: false passes --profile neon-opus to codex-review and converges on Opus.
        single = self.run_workflow([[]], base="base", profile="neon-opus", deepReview=False, reviewer=f"{RISKY['label']} ({RISKY['effort']})")
        self.assertTrue(single["result"]["ready"], single["result"])
        self.assertTrue(all("--profile neon-opus" in r for r in self.reviews()), self.reviews())
        # 4) neon-opus + models: ["opus"] (single-model lock) + deep: true runs dual fresh Opus reviews cleanly in native mode.
        locked = self.run_workflow([[]], base="base", profile="neon-opus", models=["opus"], deepReview=True, reviewer=f"{RISKY['label']} ({RISKY['effort']})")
        self.assertTrue(locked["result"]["ready"], locked["result"])
        self.assertIn("deep review r1", locked["calls"])
        self.assertIn(f"Model lock ({RISKY['label']})", (self.fake / "body.md").read_text())
        # 5) neon-lead keeps single-review default and passes --profile neon-lead.
        (self.fake / "codex.log").unlink(missing_ok=True)
        lead = self.run_workflow([[]], base="base", profile="neon-lead", deepReview=None)
        self.assertTrue(lead["result"]["ready"], lead["result"])
        self.assertNotIn("deep review r1", lead["calls"])
        self.assertTrue(all("--profile neon-lead" in r for r in self.reviews()), self.reviews())
        # 6) neon-opus with mixed allowlist + deep: true refuses before spending a round.
        for kw in ({"models": ["opus", "sol"]}, {"allowed": "sol,opus"}):
            with self.subTest(kw=kw):
                mixed = self.run_workflow([[]], base="base", profile="neon-opus", deepReview=True, **kw)
                self.assertFalse(mixed["result"]["ready"])
                self.assertEqual(mixed["result"]["roundsUsed"], 0)
                self.assertEqual(mixed["calls"], ["fetch base"])
                self.assertIn("distinct second reviewer", mixed["result"]["handBack"])
        # 7) Large prior P2 correctness rows never drop preflight profile markers silently:
        # within the 6000-char tail they still trigger the profile refusal, and beyond it fetch base fails closed.
        for count, expected_msg in ((28, "use the Codex/T3 launcher"), (35, "fetch base failed")):
            long_prior = "\n".join(
                f"- [P2] [correctness] Prior advisory {i:02d}: " + ("x" * 145)
                for i in range(count)
            )
            long_body = (
                "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
                f"Rounds used: 0 of 1.\nClean head: none yet\n\n**Remaining, not fixed here:**\n{long_prior}\n<!-- converge-pr:review:end -->\n"
            )
            trunc_refused = self.run_workflow([[]], base="base", profile="neon-opus", deepReview=True, body=long_body)
            self.assertFalse(trunc_refused["result"]["ready"])
            self.assertEqual(trunc_refused["calls"], ["fetch base"])
            self.assertIn(expected_msg, trunc_refused["result"]["handBack"])
        # 8) Interrupted single-review neon-opus (deep: false) with open P1 resumes cleanly without triggering extra-review refusal.
        bug = {"correctness": True, "severity": "P1", "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}
        interrupted = self.run_workflow(
            [[]], base="base", profile="neon-opus", deepReview=False,
            reviewer=f"{RISKY['label']} ({RISKY['effort']})",
            codex={"1": [bug]}, nulls=["fixer r1"],
        )
        self.assertFalse(interrupted["result"]["ready"])
        self.assertTrue(interrupted["result"].get("resume"), interrupted["result"])
        resumed = self.run_workflow(
            [[]], base="base", profile="neon-opus", deepReview=False,
            body=(self.fake / "body.md").read_text(),
            reviewer=f"{RISKY['label']} ({RISKY['effort']})",
            codex={"1": [bug]},
            fixers={"fixer r1": {"commit": True, "dispositions": [disp("C1.1", "fixed", test="t")]}},
        )
        self.assertTrue(resumed["result"]["ready"], resumed["result"])
        self.assertNotIn("deep review r1", resumed["calls"])

    def host_env(self) -> dict:
        """A clean, pushed PR worktree for scripts/converge-pr.js outside T3 Code."""
        subprocess.run(["git", "-C", self.wt, "checkout", "-q", "-B", "work"], check=True)
        subprocess.run(["git", "-C", self.wt, "fetch", "-q", "origin"], check=True)
        subprocess.run(["git", "-C", self.wt, "branch", "-q", "-u", "origin/work"], check=True, capture_output=True)
        (self.fake / "head").write_text(self.head())
        (self.fake / "threads.json").write_text(self.snapshot([], []))
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        return {**base_env, "WT": str(self.wt), "FAKE": str(self.fake), "PATH": f"{self.bin}:{os.environ['PATH']}",
                "HOME": str(self.home), "GIT_CONFIG_GLOBAL": "/dev/null"}

    def test_codex_host_never_runs_codex_under_an_opus_lock(self) -> None:
        env = self.host_env()
        (self.bin / "codex").write_text('#!/bin/sh\ntouch "$FAKE/codex-ran"\nexit 1\n')
        args = dict(wt=str(self.wt), base="main", pr=1, gate="true", done="x")
        for extra, lock in (({"models": ["opus"]}, ""), ({}, "opus")):
            with self.subTest(extra=extra, lock=lock):
                run = subprocess.run(["node", ROOT / "scripts/converge-pr.js"], input=json.dumps({**args, **extra}), text=True,
                                     env={**env, "AGENT_WORKFLOWS_ALLOWED_MODELS": lock}, capture_output=True)
                self.assertEqual(run.returncode, 1, run.stderr + run.stdout)
                self.assertIn("no runnable provider or CLI for allowed models", json.loads(run.stdout)["handBack"])
                self.assertFalse((self.fake / "codex-ran").exists())

    def test_codex_host_reroutes_deep_review_within_single_codex_model_lock(self) -> None:
        env = self.host_env()
        (self.bin / "codex").write_text(fill(r"""#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]
with Path(os.environ["FAKE"], "models").open("a") as log:
    print(arg("-m"), file=log)
head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
Path(arg("-o")).write_text(json.dumps({"head": head, "risky": False, "risk": "none", "evidence": ["checked"], "findings": []}))
"""))
        run = subprocess.run(["node", ROOT / "scripts/converge-pr.js"], text=True, capture_output=True,
                             input=json.dumps(dict(wt=str(self.wt), base="main", pr=1, gate="true", done="x", deep=True)),
                             env={**env, "AGENT_WORKFLOWS_ALLOWED_MODELS": "sol"})
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        self.assertEqual((self.fake / "models").read_text().splitlines(), [PRIMARY["id"], PRIMARY["id"]])
        self.assertIn("the extra review is a second run of the same model", (self.fake / "body.md").read_text())

    def test_byte_budget_pagination_and_host_direct_json_reads(self) -> None:
        self.size_repo()
        # 1) Native Claude mode: findings 0..2 each have a 2500-char file path (with a literal '{') so the 5-item
        # initial inline print exceeds the 6000-char shell tail limit and gets truncated; readAll must discard the
        # truncated suffix, restart from index 0 with clipped file paths, and read all 35 unique findings across batches.
        long_findings = [
            {"severity": "P3", "correctness": False,
             "file": ("deep/{dir}/" * 230 + f"f_{i:02d}.go") if i < 3 else f"pkg/module/sub/file_{i:02d}.go",
             "line": 100 + i, "title": f"Finding {i:02d}: " + ("x" * 108), "scenario": "s"}
            for i in range(35)
        ]
        out = self.run_workflow([[]], base="base", codex={"1": long_findings})
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertEqual(len(out["result"]["followUps"]), 35)
        for i in range(35):
            self.assertTrue(any(f"Finding {i:02d}:" in item for item in out["result"]["followUps"]), f"missing Finding {i:02d}")
        self.assertIn("read codex r1 findings 2", out["calls"])
        self.assertIn("read codex r1 findings 3", out["calls"])
        # 2) Node host mode reads the JSON file directly (zero extra read-findings pagination shell steps).
        codex = self.bin / "codex"
        codex.write_text(fill(r"""#!/usr/bin/env python3
import json, subprocess, sys
from pathlib import Path
def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]
head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
findings = [
    {"severity": "P3", "correctness": False, "file": f"pkg/f_{i:02d}.go", "line": i + 1,
     "title": f"Nit {i:02d}: " + ("y" * 100), "scenario": "s"}
    for i in range(12)
]
Path(arg("-o")).write_text(json.dumps({"head": head, "risky": False, "risk": "none", "evidence": ["checked"], "findings": findings}))
"""))
        codex.chmod(0o755)
        subprocess.run(["git", "-C", self.wt, "checkout", "-q", "-B", "work"], check=True)
        subprocess.run(["git", "-C", self.wt, "push", "-q", "-f", "origin", "work:work"], check=True)
        (self.fake / "real").touch()
        subprocess.run(["git", "-C", self.wt, "fetch", "origin"], check=True, capture_output=True)
        subprocess.run(["git", "-C", self.wt, "branch", "-u", "origin/work"], check=True, capture_output=True)
        (self.fake / "head").write_text(self.head())
        (self.fake / "body.md").write_text("")
        (self.fake / "threads.json").write_text(self.snapshot([], []))
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_ACP_MCP_", "AGENT_WORKFLOWS_ALLOWED_", "AGENT_WORKFLOWS_PROFILE"))}
        env = {**base_env, "WT": str(self.wt), "FAKE": str(self.fake), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "HOME": str(self.home), "GIT_CONFIG_GLOBAL": "/dev/null"}
        run = subprocess.run(["node", ROOT / "scripts/converge-pr.js"],
                             input=json.dumps(dict(wt=str(self.wt), base="main", pr=1, gate="true", done="x")),
                             text=True, env=env, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        res = json.loads(run.stdout)
        self.assertTrue(res["ready"])
        self.assertEqual(len(res["followUps"]), 12)
        self.assertNotIn("read codex r1 findings", run.stderr)

    def test_gh_stderr_hints_do_not_break_json_parsing(self) -> None:
        self.size_repo()
        (self.fake / "gh.hint").write_text(
            "Working...\n"
            "hint: if you need to wait for this pull request to be reviewed, merged, or closed before continuing, use this instead of polling:\n"
            "    gh event listen --resource https://github.com/o/r/pull/1 --event com.github.pull_request.review.submitted.v1\n"
            "  - It prints the first event as a JSON line on stdout and exits; run it again to wait for the next one.\n"
            "  - See `gh event listen --help` for other event types.\n"
        )
        rr1 = {"__typename": "CheckRun", "id": "RR1", "name": "Review record", "status": "COMPLETED",
               "conclusion": "FAILURE", "startedAt": "2020-01-01T00:00:00Z", "isRequired": True, "checkSuite": {"app": {"slug": "github-actions"}}}
        rr2 = {**rr1, "id": "RR2", "conclusion": "SUCCESS", "startedAt": "2099-01-01T00:00:00Z"}
        (self.fake / "q3.json").write_text(self.snapshot([], [CODERABBIT, rr1, rr2]))
        # 1) Native Claude mode: read bots, bot thread parsing, check CI, write PR body, and check review record all succeed.
        out = self.run_workflow(
            [[thread(1, "**Nitpick** minor nit")]], base="base",
            contexts=[CODERABBIT, rr1],
            fixers={"bot fixer": {"dispositions": [disp("B1", "follow-up")]}},
        )
        (self.fake / "q3.json").unlink(missing_ok=True)
        self.assertTrue(out["result"]["ready"], out["result"])
        self.assertIn(f"Clean head: {self.head()} from ", (self.fake / "body.md").read_text())
        self.assertTrue(any("B1" in b for b in out["result"]["bots"]), out["result"]["bots"])

        # 2) MOVED detected by both converge-ops.js AND the trailing remote check even when gh emits stderr hints.
        (self.fake / "n").unlink(missing_ok=True)
        (self.fake / "q1.json").write_text(json.dumps({
            "data": {"node": {"headRefOid": self.head(), "baseRefName": "other",
                              "commits": {"nodes": [{"commit": {"oid": self.head(), "statusCheckRollup": {"contexts": {"nodes": []}}}}]},
                              "reviewThreads": {"nodes": []}}}
        }))
        moved = self.run_workflow([[]], base="base")
        (self.fake / "q1.json").unlink()
        self.assertFalse(moved["result"]["ready"])
        self.assertIn("PR base moved during review", moved["result"]["handBack"])
        # Retarget after converge-ops.js finishes so only the trailing remote check emits MOVED alongside gh hints.
        subprocess.run(["git", "-C", self.wt, "branch", "-f", "other", "base"], check=True)
        (self.fake / "retarget.after.ops").touch()
        moved_remote = self.run_workflow([[]], base="base")
        (self.fake / "target").unlink(missing_ok=True)
        self.assertFalse(moved_remote["result"]["ready"])
        self.assertIn("PR base moved during review", moved_remote["result"]["handBack"])

        # 3) checkFailure still extracts structured gate failure diagnostics when trailing stderr follows the JSON line.
        gate_fail = self.run_workflow(
            [[]], base="base", gate="echo boom >&2; exit 1",
            shell_suffix={"codex r1": "\nWorking...\nhint: trailing stderr\n  - See `gh event listen --help`\n"},
        )
        self.assertFalse(gate_fail["result"]["ready"])
        self.assertTrue(gate_fail["result"].get("failure", {}).get("logPath"))
        self.assertIn("boom", gate_fail["result"]["failure"]["diagnostic"])

        # 4) Native readAll ignores malformed brace-prefixed banners and unrelated JSON diagnostics on subsequent batches,
        #    while rejecting a damaged real finding row (missing contiguous index) so a P1 can never silently vanish.
        seven = [{"severity": "P3", "correctness": False, "file": f"f_{i}.go", "line": i + 1, "title": f"Nit {i}", "scenario": "s"} for i in range(7)]
        paginated = self.run_workflow(
            [[]], base="base", codex={"1": seven},
            shell_suffix={"read codex r1 findings 2": "\n{malformed stderr banner\n{\"diag\":\"unrelated\"}\n"},
        )
        self.assertTrue(paginated["result"]["ready"], paginated["result"])
        self.assertEqual(len(paginated["result"]["followUps"]), 7)
        with_p1 = [*seven[:5], {"severity": "P1", "correctness": True, "file": "bad.go", "line": 9, "title": "real bug", "scenario": "s"}, seven[6]]
        damaged = self.run_workflow(
            [[]], base="base", codex={"1": with_p1},
            shell_replace={"read codex r1 findings 2": ['"detail":"s"}', '"detail":"s"']},
        )
        self.assertFalse(damaged["result"]["ready"])
        self.assertIn("out of sequence", damaged["result"]["handBack"])

        # 5) Node host mode (scripts/converge-pr.js) also handles gh stderr hints cleanly.
        env = self.host_env()
        (self.bin / "codex").write_text(fill(r"""#!/usr/bin/env python3
import json, subprocess, sys
from pathlib import Path
def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]
head = subprocess.check_output(["git", "-C", arg("-C"), "rev-parse", "HEAD"], text=True).strip()
Path(arg("-o")).write_text(json.dumps({"head": head, "risky": False, "risk": "none", "evidence": ["checked"], "findings": []}))
"""))
        (self.bin / "codex").chmod(0o755)
        (self.fake / "body.md").write_text("")
        run = subprocess.run(["node", ROOT / "scripts/converge-pr.js"],
                             input=json.dumps(dict(wt=str(self.wt), base="main", pr=1, gate="true", done="x")),
                             text=True, env=env, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        res = json.loads(run.stdout)
        self.assertTrue(res["ready"], res)
        self.assertIn(f"Clean head: {self.head()} from ", (self.fake / "body.md").read_text())

    def test_pre_fix_judge_descopes_rejects_and_triggers_redesign(self) -> None:
        bug1 = {"severity": "P1", "correctness": True, "file": "a.go", "line": 1, "title": "real edge", "scenario": "s"}
        bug2 = {"severity": "P1", "correctness": True, "file": "a.go", "line": 2, "title": "speculative", "scenario": "s"}
        # Judge descopes C1.1 and rejects C1.2 -> zero items reach fixer, PR is ready with no churn!
        settled = self.run_workflow(
            [[]], codex={"1": [bug1, bug2]},
            judge={"case_action": "proceed", "verdicts": [
                {"id": "C1.1", "verdict": "descope", "reason": "rare edge for follow-up"},
                {"id": "C1.2", "verdict": "not-real", "reason": "contradicts non-goal"},
            ]},
        )
        self.assertTrue(settled["result"]["ready"], settled["result"])
        self.assertNotIn("fixer r1", settled["calls"])
        self.assertTrue(any("C1.1" in f for f in settled["result"]["followUps"]))
        self.assertTrue(any("C1.2" in r for r in settled["result"]["rejected"]))

        # Judge calls redesign -> stops immediately without launching fixer!
        redesign = self.run_workflow(
            [[]], codex={"1": [bug1]},
            judge={"case_action": "redesign", "verdicts": [{"id": "C1.1", "verdict": "redesign", "reason": "over-abstracted"}]},
        )
        self.assertFalse(redesign["result"]["ready"])
        self.assertIn("redesign", redesign["result"]["handBack"])
        self.assertNotIn("fixer r1", redesign["calls"])

    def test_draft_size_stop_pauses_before_review(self) -> None:
        # Draft exceeding 800 gross & 300 net stops BEFORE spending a review!
        big_base = self.size_repo(extra=850)
        stopped_draft = self.run_workflow([[]], base=big_base)
        self.assertFalse(stopped_draft["result"]["ready"])
        self.assertIn("size stop:", stopped_draft["result"]["handBack"])
        self.assertNotIn("codex r1", stopped_draft["calls"])

    def test_fixer_growth_stop_pauses_before_publishing(self) -> None:
        # Fixer growing diff by >+200 gross (with net > 250) pauses BEFORE publishing,
        # even when a stale prior Draft line had a larger count!
        small_base = self.size_repo(extra=100)
        bug = {"severity": "P1", "correctness": True, "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}
        stale_body = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            "Draft: 900 non-test lines (900 added, 0 deleted, 0 moved; 1 files).\n"
            "Rounds used: 0 of 2.\nClean head: none yet\n<!-- converge-pr:review:end -->\n"
        )
        stopped_growth = self.run_workflow(
            [[]], base=small_base, body=stale_body, codex={"1": [bug]},
            fixers={"fixer r1": {"commit": True, "grow": 260, "dispositions": [disp("C1.1", "fixed", test="t")]}},
        )
        self.assertFalse(stopped_growth["result"]["ready"])
        self.assertIn("growth stop:", stopped_growth["result"]["handBack"])
        self.assertNotIn("publish 1", stopped_growth["calls"])

    def test_draft_size_stop_preserves_prior_open_risks(self) -> None:
        # Pre-review size stop must NOT overwrite prior unresolved P1 findings in PR body.
        big_base = self.size_repo(extra=850)
        prior_body = (
            "Intro\n\n<!-- converge-pr:review:start -->\n### Review\n\n"
            "Rounds used: 1 of 2. Handed back: findings still open\n"
            "Clean head: none yet\n\n**Remaining, not fixed here:**\n"
            "- C1.1 P1 a.go:1: [correctness] existing blocker\n"
            "<!-- converge-pr:review:end -->\n"
        )
        stopped = self.run_workflow([[]], base=big_base, body=prior_body)
        self.assertFalse(stopped["result"]["ready"])
        self.assertFalse(stopped["result"].get("bodyWritten"))
        self.assertIn("existing blocker", (self.fake / "body.md").read_text())

    def test_judge_rejects_invalid_verdicts(self) -> None:
        # Unknown judge verdict must fail closed, never silently approve as not-real.
        bug = {"severity": "P1", "correctness": True, "file": "a.go", "line": 1, "title": "bug", "scenario": "s"}
        bad_judge = self.run_workflow(
            [[]], codex={"1": [bug]},
            judge={"case_action": "proceed", "verdicts": [{"id": "C1.1", "verdict": "bogus", "reason": "nope"}]},
        )
        self.assertFalse(bad_judge["result"]["ready"])
        self.assertIn("invalid verdict", bad_judge["result"]["handBack"])


if __name__ == "__main__":
    unittest.main()
