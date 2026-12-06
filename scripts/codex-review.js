#!/usr/bin/env node
// codex-review <base> [--since <sha>] [--pr <n> [--last]] [--wait <sec>]: one Codex (gpt-6.2-sol, high) review of the
// pushed, clean HEAD of the checkout it runs in; when Codex is over its usage or rate limit, and only then, a fresh
// Claude Opus 5.5 (high) runs the same review. Prints {head, base, since, reviewer, risky, risk, counted, findings};
// reviewer names the model that ran, and counted leaves out P3. --since reviews only what changed after that commit.
// --pr writes the result into the PR body's review section as round 1 of 3 (0 for a risky change, which goes to
// converge-pr), with a Clean head line naming HEAD only when the change is not risky and nothing counts; with --last (the
// re-review after the one fix round), when no P0 or P1 is left, listing the rest as remaining. It refuses a PR that used
// more rounds. Exit 75: still running, run the same
// command again; 3: no usable review; 2: refused.
const fs = require('node:fs')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')

const MODEL = 'gpt-6.2-sol', FALLBACK = 'claude-opus-5-5'
const NAMES = { codex: `Codex (${MODEL}, high)`, claude: `Claude Opus 5.5 (high; Codex was over its usage limit)` }
const START = '<!-- converge-pr:review:start -->', END = '<!-- converge-pr:review:end -->'
const die = (code, msg) => { process.stderr.write(`${msg}\n`); process.exit(code) }
const run = (cmd, args, opts = {}) => {
  const r = spawnSync(cmd, args, { encoding: 'utf8', maxBuffer: 1 << 28, ...opts })
  if (r.status !== 0) die(2, `${cmd} ${args.join(' ')} failed: ${(r.stderr || r.error || '').toString().trim()}`)
  return r.stdout.trim()
}
const git = (...a) => run('git', a)
const read = (f) => { try { return fs.readFileSync(f, 'utf8') } catch { return '' } }
const sleep = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms)

const o = { _: [] }
for (let a = process.argv.slice(2), i = 0; i < a.length; i++) {
  if (['--since', '--pr', '--wait'].includes(a[i])) o[a[i]] = a[++i] ?? die(2, `${a[i - 1]} needs a value`)
  else if (a[i] === '--now' || a[i] === '--last') o[a[i].slice(2)] = true
  else o._.push(a[i])
}
if (o._.length !== 1) die(2, 'usage: codex-review <base> [--since <sha>] [--pr <n> [--last]] [--wait <sec>]')

const root = git('rev-parse', '--show-toplevel')
const head = git('rev-parse', 'HEAD')
if (git('status', '--porcelain')) die(2, 'commit first: the checkout has uncommitted changes')
if (spawnSync('git', ['rev-parse', '@{u}'], { encoding: 'utf8' }).stdout.trim() !== head) die(2, 'push first: HEAD is not its upstream')
const sha = (r) => git('rev-parse', '--verify', '--end-of-options', `${r}^{commit}`)
const base = sha(o._[0]), since = o['--since'] ? sha(o['--since']) : ''
const dir = path.join(git('rev-parse', '--path-format=absolute', '--git-common-dir'), 'codex-review', [head, base, since].filter(Boolean).map((s) => s.slice(0, 12)).join('-'))
const at = (f) => path.join(dir, f)

const str = { type: 'string' }
const FINDING = { type: 'object', additionalProperties: false, required: ['severity', 'file', 'line', 'title', 'scenario'], properties: { severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] }, file: str, line: { type: 'number' }, title: str, scenario: str } }
const REVIEW = { type: 'object', additionalProperties: false, required: ['head', 'risky', 'risk', 'findings'], properties: { head: str, risky: { type: 'boolean' }, risk: str, findings: { type: 'array', items: FINDING } } }

if (o.now) {
  // A detached checkout of HEAD, so edits made while the review runs never reach it.
  const tree = at('tree')
  spawnSync('git', ['worktree', 'remove', '--force', tree])
  git('worktree', 'add', '-q', '--detach', '--force', tree, head)
  const prompt = `Review the change at ${head}, checked out in this directory. Only inspect and report: never edit, commit, push, post or start another review.
${since ? `This verifies fixes. Read git diff ${since}..HEAD, with git diff ${base}...HEAD for context, and report only what ${since}..HEAD broke or left wrong.` : `Read git diff ${base}...HEAD and the code around it.`}
Follow this repository's AGENTS.md or CLAUDE.md where it says how to judge a change.
A finding needs a realistic trigger (who or what hits it) and a material effect, with evidence; trace it to its end (callers, the other side of a contract) before reporting it. A problem the base already has counts only if this diff copies it or newly reaches it; otherwise report it as P3 titled "Pre-existing: ...". Severity: P0/P1 a real bug or security gap; P2 a concrete correctness, test or design problem; P3 a nit. No findings is a valid answer.
Return head: the full HEAD SHA you reviewed. findings: severity, file relative to the repository root, line (0 if none), title, and scenario: who hits it, the trigger and the effect. risky: true if the whole change (git diff ${base}...HEAD) changes state, concurrency, persistence, a protocol, security, data ownership or a public contract (an API, schema, CLI, config key or file format others rely on), adds or changes a dependency, or re-derives data another component already serves, or if you are unsure; risk: which, in a few words, or "none".`
  fs.writeFileSync(at('prompt.md'), prompt)
  fs.writeFileSync(at('schema.json'), JSON.stringify(REVIEW))
  // An empty, prose or wrong-commit answer is no review.
  const usable = (v) => v && v.head === head && Array.isArray(v.findings) ? v : null
  const parse = (text, pick = (v) => v) => { try { return usable(pick(JSON.parse(text))) } catch { return null } }
  let r = null, reviewer = 'codex', limited = false
  for (let i = 1; i <= 2 && !r && !limited; i++) {
    fs.rmSync(at('answer.json'), { force: true })
    const c = spawnSync('codex', ['exec', '--sandbox', 'read-only', '-m', MODEL, '-c', 'model_reasoning_effort="high"', '-C', tree, '--output-schema', at('schema.json'), '-o', at('answer.json'), '--', prompt],
      { stdio: ['ignore', 'ignore', fs.openSync(at(`codex${i}.log`), 'w')], timeout: 3 * 3600000 })
    r = c.status === 0 ? parse(read(at('answer.json'))) : null
    // Only Codex's last line is its own error; earlier lines relay the code and tool output it read.
    limited = !r && /usage limit|rate.?limit|too many requests|\b429\b/i.test(read(at(`codex${i}.log`)).trim().split('\n').pop())
  }
  // Read-only tools in the same detached copy; it sees nothing of the other reviewer's work.
  for (let i = 1; i <= 2 && !r && limited; i++) {
    reviewer = 'claude'
    const c = spawnSync('claude', ['-p', '--model', FALLBACK, '--effort', 'high', '--output-format', 'json', '--no-session-persistence', '--json-schema', JSON.stringify(REVIEW),
      '--allowedTools', 'Read,Grep,Glob,Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git rev-parse:*),Bash(git status:*)', '--disallowedTools', 'Edit,Write,NotebookEdit', '--', prompt],
    { cwd: tree, encoding: 'utf8', maxBuffer: 1 << 28, stdio: ['ignore', 'pipe', fs.openSync(at(`claude${i}.log`), 'w')], timeout: 3 * 3600000 })
    r = c.status === 0 ? parse(c.stdout, (v) => v.structured_output) : null
  }
  spawnSync('git', ['worktree', 'remove', '--force', tree])
  if (!r) die(3, `no usable review after two tries${limited ? ' (Codex was over its usage limit; Claude also failed)' : ''}: ${dir}`)
  console.log(JSON.stringify({ head, base, since, reviewer: NAMES[reviewer], risky: r.risky, risk: r.risk, counted: r.findings.filter((f) => f.severity !== 'P3').length, findings: r.findings }))
  process.exit(0)
}

// Detached, so a long review outlives the calling shell's timeout; a finished run with the same key only prints again.
const key = `${head} ${base} ${since} ${MODEL}`
const alive = () => { try { return process.kill(Number(read(at('pid')) || NaN), 0) } catch (e) { return e.code === 'EPERM' } }
const same = read(at('key')) === key
if (!same && read(at('pid')) && !read(at('exit')) && alive()) die(2, `another review is running in ${dir}`)
if (!same || read(at('seen')) || (!read(at('exit')) && !alive())) {
  fs.mkdirSync(dir, { recursive: true })
  for (const f of ['exit', 'seen', 'out']) fs.rmSync(at(f), { force: true })
  fs.writeFileSync(at('key'), key)
  const c = spawn('sh', ['-c', 'd=$1; shift; "$@" > "$d/out" 2> "$d/log"; echo $? > "$d/exit.tmp"; mv "$d/exit.tmp" "$d/exit"', 'sh', dir, process.execPath, __filename, base, '--now', ...(since ? ['--since', since] : [])], { cwd: root, detached: true, stdio: 'ignore' })
  fs.writeFileSync(at('pid'), String(c.pid))
  c.unref()
}
for (const until = Date.now() + Number(o['--wait'] || 540) * 1000; !read(at('exit')); sleep(2000)) {
  if (!alive()) sleep(1000) // the exit file lands just after the process ends
  if (!alive() && !read(at('exit'))) fs.writeFileSync(at('exit'), '70')
  else if (Date.now() > until) die(75, `still running; run the same command again to keep waiting (log: ${at('log')})`)
}
const code = Number(read(at('exit')))
if (code !== 0) { fs.writeFileSync(at('seen'), 'yes'); die(code, `${read(at('out')).slice(-1500)}\n${read(at('log')).slice(-2500)}`) }
const out = read(at('out')).trim()
if (o['--pr']) {
  const v = JSON.parse(out)
  const pr = JSON.parse(run('gh', ['pr', 'view', o['--pr'], '--json', 'body,headRefOid']))
  if (pr.headRefOid !== head) die(2, `PR ${o['--pr']} is at ${pr.headRefOid}, not the reviewed ${head}`)
  const body = (pr.body || '').replace(/\r/g, '')
  const used = Math.max(0, ...[...body.matchAll(/^Rounds used: (\d+) of /gm)].map((m) => Number(m[1])))
  if (used > (o.last ? 1 : 0)) die(2, `PR ${o['--pr']} already used ${used} review round(s); the owner decides what runs next`)
  const lines = v.findings.map((f) => `- [${f.severity}] ${f.title} (${f.file}${f.line ? `:${f.line}` : ''})`.replace(/\s+/g, ' '))
  // The re-review ends the small path: what is left is listed as remaining, and only a P0 or P1 keeps the head unclean.
  // A risky change is not small: converge-pr reviews it, and this review uses none of its rounds.
  const blocks = v.risky || (o.last ? v.findings.some((f) => f.severity <= 'P1') : v.counted > 0)
  const said = `${v.reviewer} reviewed ${head}${since ? ` since ${since}` : ''} against ${base}: ${v.findings.length} findings, ${v.counted} counted${o.last ? '; re-review after the one fix round, so these remain' : ''}.`
  const section = [START, '### Review', '', said, ...lines, ...(v.risky ? [`Not small (${v.risk}): run converge-pr.`] : []), `Rounds used: ${v.risky && !o.last ? 0 : 1} of 3.`, `Clean head: ${blocks || since ? 'none yet' : head}`, END].join('\n')
  const s = body.split('\n').indexOf(START), e = body.split('\n').indexOf(END)
  const next = s >= 0 && e > s ? [...body.split('\n').slice(0, s), section, ...body.split('\n').slice(e + 1)].join('\n') : `${body}\n\n${section}\n`
  fs.writeFileSync(at('body.md'), next)
  run('gh', ['pr', 'edit', o['--pr'], '--body-file', at('body.md')])
}
console.log(out)
