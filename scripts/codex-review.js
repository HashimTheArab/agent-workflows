#!/usr/bin/env node
// codex-review <base> [--done <outcomes>] [--approach | --opus-first] [--since <sha>] [--pr <n> [--last]] [--wait <sec>]
// Review the pushed, clean HEAD with Sol or, with --opus-first, Opus 5.5. Only usage limits trigger a fallback. Prints
// {head, base, since, evidence, reviewer, risky, risk, counted, findings}; --approach checks a clean local commit with Opus 5.5
// (quota-only Astra fallback) and prints {head, base, reviewer, approach}. --since and --pr also include handoff and beforeReply;
// reviewer names the one that ran, and counted leaves out only non-correctness P3s. --since reviews only what changed after that commit.
// --pr (base must be the PR's) writes the result into the PR body's review section; a small, low-risk change gets a
// Clean head line naming HEAD only when nothing counts, or with --last (the one re-review, on the fixed head) when no
// P0, P1 or correctness finding is left. With --since <clean head> --pr <n> on a PR that already has a Clean head
// (or owner-accepted head), up to 2 small (<=200 non-test lines) clean follow-up reviews advance Clean head in place.
// Exit 75: still running, run the same command again; 3: no usable review; 2: refused.
const fs = require('node:fs')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')
const t3 = require(path.join(__dirname, 't3-delegate.js'))

const MODEL = t3.SOL, ASTRA = 'gpt-6.3-astra', OPUS = 'claude-opus-5-5'
const NAMES = { astra: `Codex (${ASTRA}, high, Opus was over its usage limit)`, codex: `Codex (${MODEL}, high)`, opus: 'Claude Opus 5.5 (high)', claude: `Claude Opus 5.5 (high; Codex was over its usage limit)` }
const SMALL_LINES = 50, FOLLOWUP_MAX_LINES = 200, FOLLOWUP_MAX_ROUNDS = 2
// Fixed patterns, not a model's choice, decide what is not counted: tests, fixtures, snapshots, lockfiles, generated files.
const SKIP = ['test', 'tests', '__tests__', 'testdata', 'fixtures', '__snapshots__', 'generated'].map((d) => `**/${d}/**`).concat(
  ['*_test.*', '*.test.*', '*.spec.*', 'test_*.py', '*Test.*', '*Tests.*', '*.snap', '*.lock', '*.lockb', 'package-lock.json', 'pnpm-lock.yaml', 'go.sum', '*.pb.go', '*_pb2.py', '*.gen.*', '*.generated.*', '*_generated.*', '*.min.js'].map((f) => `**/${f}`))
const START = '<!-- converge-pr:review:start -->', END = '<!-- converge-pr:review:end -->'
const HISTORY = '<!-- codex-review:history:start -->', HISTORY_END = '<!-- codex-review:history:end -->'
const die = (code, msg) => { process.stderr.write(`${msg}\n`); process.exit(code) }
const run = (cmd, args, opts = {}) => {
  const r = spawnSync(cmd, args, { encoding: 'utf8', maxBuffer: 1 << 28, ...opts })
  if (r.status !== 0) die(2, `${cmd} ${args.join(' ')} failed: ${(r.stderr || r.error || '').toString().trim()}`)
  return r.stdout.trim()
}
const git = (...a) => run('git', a)
const read = (f) => { try { return fs.readFileSync(f, 'utf8') } catch { return '' } }
const { setTimeout: sleep } = require('node:timers/promises')
function acquire(file) {
  const lock = fs.openSync(file, 'a')
  const held = spawnSync('perl', ['-MFcntl=:flock', '-e', 'flock(STDIN, LOCK_EX) or die "flock: $!\\n"'], { stdio: [lock, 'ignore', 'inherit'] })
  if (held.status !== 0) die(2, `could not lock ${file}${held.error ? `: ${held.error.message}` : ''}`)
  return lock
}

const o = { _: [] }
for (let a = process.argv.slice(2), i = 0; i < a.length; i++) {
  if (['--since', '--pr', '--wait', '--now', '--done', '--approach-timeout'].includes(a[i])) o[a[i]] = a[++i] ?? die(2, `${a[i - 1]} needs a value`)
  else if (a[i] === '--approach') o.approach = true
  else if (a[i] === '--opus-first') o.opusFirst = true
  else if (a[i] === '--last') o.last = true
  else o._.push(a[i])
}
if (o._.length !== 1) die(2, 'usage: codex-review <base> [--approach --done <brief> [--approach-timeout <sec>] | --opus-first] [--since <sha>] [--pr <n> [--last]] [--wait <sec>]')

const done = (o['--done'] || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean)
const approachTimeout = Number(o['--approach-timeout'] ?? 300)
if ('--approach-timeout' in o && (!o.approach || !Number.isInteger(approachTimeout) || approachTimeout < 1 || approachTimeout > 10800)) {
  die(2, '--approach-timeout requires --approach and a whole number of seconds from 1 to 10800')
}
if (o.approach) {
  if (!done.length || '--pr' in o || '--since' in o || o.last) die(2, '--approach requires --done and cannot record or re-review a PR')
  o.opusFirst = true
}
if (o.last && o['--since']) die(2, '--last cannot be combined with --since')
if ((o['--pr'] || '--done' in o) && !done.length) die(2, 'supply the current request with --done before recording a review')
const root = git('rev-parse', '--show-toplevel')
const sha = (r) => git('rev-parse', '--verify', '--end-of-options', `${r}^{commit}`)
// The worker (--now <head>) reviews the head its caller checked, even if the checkout has moved since.
const head = o['--now'] ? sha(o['--now']) : git('rev-parse', 'HEAD')
if (!o['--now'] && git('status', '--porcelain')) die(2, 'commit first: the checkout has uncommitted changes')
if (!o.approach && !o['--now'] && spawnSync('git', ['rev-parse', '@{u}'], { encoding: 'utf8' }).stdout.trim() !== head) die(2, 'push first: HEAD is not its upstream')
const base = sha(o._[0]), since = o['--since'] ? sha(o['--since']) : ''
const mergeBase = git('merge-base', '--all', base, head)
if (!mergeBase || mergeBase.includes('\n')) die(2, 'review requires a unique merge base')
const common = git('rev-parse', '--path-format=absolute', '--git-common-dir')
const request = done.length ? require('node:crypto').createHash('sha256').update(JSON.stringify(done)).digest('hex') : ''
const dir = path.join(common, o.approach ? 'approach-review' : o.opusFirst ? 'opus-review' : 'codex-review', [head, base, since, request].filter(Boolean).map((s) => s.slice(0, 12)).join('-'))
const at = (f) => path.join(dir, f)

const str = { type: 'string' }
const FINDING = { type: 'object', additionalProperties: false, required: ['correctness', 'severity', 'file', 'line', 'title', 'scenario'], properties: { correctness: { type: 'boolean' }, severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] }, file: str, line: { type: 'number' }, title: str, scenario: str } }
const REVIEW = o.approach
  ? { type: 'object', additionalProperties: false, required: ['head', 'approach'], properties: { head: str, approach: str } }
  : { type: 'object', additionalProperties: false, required: ['head', 'risky', 'risk', 'findings'], properties: { head: str, risky: { type: 'boolean' }, risk: str, findings: { type: 'array', items: FINDING } } }

if (!o.approach && done.length) {
  REVIEW.required.push('evidence')
  REVIEW.properties.evidence = { type: 'array', items: str }
}
if (o['--now']) {
  (async () => {
  // A detached checkout of that head, so edits made while the review runs never reach it.
  const tree = at('tree')
  const idle = path.join(common, 'codex-review-idle')
  const removeTree = () => spawnSync('git', ['worktree', 'remove', '--force', tree])
  const activeCancels = new Set()
  let exiting = false
  for (const sig of ['SIGINT', 'SIGTERM']) {
    process.once(sig, () => {
      if (exiting) return
      exiting = true
      Promise.allSettled([...activeCancels].map((fn) => fn(`interrupted by ${sig}`)))
        .finally(() => { removeTree(); process.exit(sig === 'SIGINT' ? 130 : 143) })
    })
  }
  function moveTree(from, to) {
    const lock = acquire(`${idle}.lock`)
    try {
      return Boolean(fs.lstatSync(from, { throwIfNoEntry: false })?.isDirectory()) && !fs.lstatSync(to, { throwIfNoEntry: false }) && spawnSync('git', ['worktree', 'move', from, to]).status === 0
    } finally {
      fs.closeSync(lock)
    }
  }
  function reuseTree() {
    if (process.env.GIT_DIR || process.env.GIT_WORK_TREE || process.env.GIT_INDEX_FILE || !moveTree(idle, tree)) return false
    return spawnSync('git', ['-C', tree, 'switch', '-q', '--detach', head]).status === 0 && treeClean()
  }
  function treeClean() {
    const inTree = (...args) => spawnSync('git', ['-C', tree, ...args], { encoding: 'utf8', maxBuffer: 1 << 28 })
    const tracked = inTree('ls-files', '-v', '-z')
    if (tracked.status !== 0 || tracked.stdout.split('\0').some((entry) => entry && !entry.startsWith('H '))) return false
    const nonEmpty = (p) => { try { return fs.readdirSync(path.join(tree, p)).length > 0 } catch { return true } }
    const staged = inTree('ls-files', '-s', '-z')
    if (staged.status !== 0 || staged.stdout.split('\0').some((entry) => entry.startsWith('160000 ') && nonEmpty(entry.slice(entry.indexOf('\t') + 1)))) return false
    const state = inTree('-c', 'status.showStash=false', 'status', '--porcelain=v2', '--branch', '--ignored', '--untracked-files=all', '--ignore-submodules=none')
    return state.status === 0 && state.stdout.trim() === `# branch.oid ${head}\n# branch.head (detached)`
  }
  if (!reuseTree()) {
    removeTree()
    git('worktree', 'add', '-q', '--detach', '--force', tree, head)
  }
  const prompt = o.approach ? `Assess the approach at ${head}. Only inspect and report. Never edit, commit, push, post or start another review.
Read git diff ${base}...HEAD and the surrounding code. The brief may describe a proposed design before implementation.
Problem and requested outcomes: ${JSON.stringify(done)}
Is this the best way to solve the problem? Consider a simpler alternative. Return the full head SHA and a short recommendation in approach, with concrete reasons and trade-offs.` : `Review the change at ${head}, checked out in this directory. Only inspect and report: never edit, commit, push, post or start another review.
${since ? `This verifies fixes. Read git diff ${since}..HEAD, with git diff ${base}...HEAD for context, and report only what ${since}..HEAD broke or left wrong.` : `Read git diff ${base}...HEAD and the code around it.`}
${done.length ? `Current requested outcomes, in order: ${JSON.stringify(done)}
Return exactly ${done.length} short public evidence strings (no private data or logs), one per line in order, citing code or checks at this head. Report missing or contradicted outcomes as correctness findings. An intentional behavior change requested here is not a regression. Check that tests, fixtures and snapshots still enforce it. A changed expectation alone proves nothing. Keep optional simplifications advisory (P3).` : ''}
Follow this repository's AGENTS.md or CLAUDE.md where it says how to judge a change.
A finding needs a realistic trigger (who or what hits it) and a material effect, with evidence; trace it to its end (callers, the other side of a contract) before reporting it. A problem the base already has counts only if this diff copies it or newly reaches it; otherwise report it as P3 titled "Pre-existing: ...". Severity: P0/P1 a real bug or security gap; P2 a concrete correctness, test or design problem; P3 a nit. No findings is a valid answer.
Set correctness independently of priority. Mark it true for a new or newly reachable behavior risk, including reliance on an unproved invariant. Fit the caller, assumption and effect in a public title of at most 120 characters. False for style and unrelated pre-existing issues.
For public APIs consider any caller the contract allows. For reused storage check who owns adjacent data, how long results stay valid and whether two live results can overlap. Spare capacity and one current caller do not prove ownership.
Return head: the full HEAD SHA you reviewed. findings: severity, file relative to the repository root, line (0 if none), title, and scenario: who hits it, the trigger and the effect. risky: true only if the whole change (git diff ${base}...HEAD) changes concurrency, persistence, a protocol, security, data ownership or a public contract (an API, schema, CLI, config key or file format others rely on), adds or changes a runtime dependency, or re-derives data another component already serves; false for ordinary edits; risk: which, in a few words, or "none".`
  fs.writeFileSync(at('prompt.md'), prompt)
  fs.writeFileSync(at('schema.json'), JSON.stringify(REVIEW))
  // An empty, prose or wrong-commit answer is no review.
  const usable = (v) => {
    if (v?.head !== head) return null
    if (o.approach) return typeof v.approach === 'string' && v.approach.trim() ? v : null
    return typeof v.risky === 'boolean' && (!done.length || (Array.isArray(v.evidence) && v.evidence.length === done.length && v.evidence.every(e => typeof e === 'string' && e.trim()))) && Array.isArray(v.findings) && v.findings.every((f) => typeof f?.correctness === 'boolean') ? v : null
  }
  const parse = (text) => { try { return JSON.parse(text) } catch { return null } }
  const limit = /usage limit|rate.?limit|too many requests|\b429\b|hit your .*limit/i
  const isApproachLimit = (raw) => {
    if (typeof raw !== 'string' || !raw.trim()) return false
    const trimmed = raw.trim()
    const message = trimmed.replace(/ · resets [^\r\n]+$/i, '')
    const usageLimit = /^(?:(?:API Error: 429 )?(?:Claude(?: AI)?|Opus) |Your )?usage limit(?: (?:has been )?(?:reached|exceeded))?[.!]?$/i
    const accountLimit = /^you(?:['’]ve| have)? (?:hit|reached|exceeded) your (?:(?:session|weekly|daily|monthly|5-hour) (?:Opus )?(?:usage )?|Opus (?:usage )?|usage )limit[.!]?$/i
    const resetNotice = /^you['’]ve hit your limit · resets [^\r\n]+$/i
    return usageLimit.test(message) || accountLimit.test(message) || resetNotice.test(trimmed)
  }
  const processDeadline = o.approach
    ? { timeout: approachTimeout * 1000, killSignal: 'SIGKILL' }
    : { timeout: 3 * 3600000 }
  const timedOut = (child) => child.error?.code === 'ETIMEDOUT'
  let t3CapsLoaded = false, t3Caps = null
  const getT3Caps = async () => {
    if (t3CapsLoaded) return t3Caps
    t3CapsLoaded = true
    if (!t3.isAvailable()) return null
    const r = await t3.callToolAsync('orchestrator_capabilities', {})
    if (r.ok) t3Caps = r.data
    return t3Caps
  }
  const runViaT3 = async ({ driverKinds, model, allowAnyDriver = false, name, strictApproachLimit = false }) => {
    const caps = await getT3Caps()
    const target = caps && t3.resolveTarget(caps, { driverKinds, model, effort: 'high', allowAnyDriver })
    if (!target) return null
    const answer = at(`${name}.json`)
    fs.rmSync(answer, { force: true })
    fs.writeFileSync(at('t3.active'), '1')
    let res
    try {
      res = await t3.runTaskAsync({
        target,
        prompt,
        schema: REVIEW,
        role: o.approach ? 'design' : 'review',
        title: `${o.approach ? 'Approach check' : 'Review'} ${head.slice(0, 7)} (${model})`,
        cwd: tree,
        readOnly: true,
        timeoutMs: processDeadline.timeout,
        validate: (v) => Boolean(usable(v)),
        onCancelRegister: (cancel) => {
          activeCancels.add(cancel)
          return () => activeCancels.delete(cancel)
        },
      })
    } finally {
      fs.rmSync(at('t3.active'), { force: true })
    }
    const logLines = [
      `t3-delegate: provider=${target.providerInstanceId} model=${target.model} options=${JSON.stringify(target.options)}`,
      `taskId=${res.taskId || ''} status=${res.status || ''} ok=${res.ok}`,
      res.error ? `error=${res.error}` : '',
      res.text ? `--- summary ---\n${res.text}` : '',
    ].filter(Boolean).join('\n') + '\n'
    fs.writeFileSync(at(`${name}.log`), logLines)
    // A T3 child can still reach the original checkout by absolute path.
    const parent = spawnSync('git', ['-C', root, 'status', '--porcelain=v2', '--branch', '--untracked-files=all', '--ignore-submodules=none'], { encoding: 'utf8' })
    if (!treeClean() || parent.status !== 0 || !parent.stdout.startsWith(`# branch.oid ${head}\n`) || /^[^#]/m.test(parent.stdout)) {
      return { result: null, timedOut: res.timedOut, limited: false }
    }
    if (res.ok && res.result) {
      fs.writeFileSync(answer, JSON.stringify(res.result))
      return { result: res.result, timedOut: false, limited: false }
    }
    const limited = strictApproachLimit
      ? (!res.timedOut && res.status !== 'completed' && isApproachLimit(res.text || res.error))
      : (!res.timedOut && res.status !== 'completed' && limit.test(res.text || res.error || ''))
    return { result: null, timedOut: Boolean(res.timedOut), limited }
  }
  const codex = async (model, name) => {
    const viaT3 = await runViaT3({ driverKinds: ['codex'], model, name })
    if (viaT3) return viaT3
    const answer = at(`${name}.json`)
    fs.rmSync(answer, { force: true })
    const log = fs.openSync(at(`${name}.log`), 'w')
    const c = spawnSync('codex', ['exec', '--ephemeral', '--sandbox', 'read-only', '-m', model, '-c', 'model_reasoning_effort="high"', '-C', tree, '--output-schema', at('schema.json'), '-o', answer, '--', prompt],
      { stdio: ['ignore', 'ignore', log], ...processDeadline })
    fs.closeSync(log)
    const result = c.status === 0 ? usable(parse(read(answer))) : null
    return { result, timedOut: timedOut(c), limited: !result && limit.test(read(at(`${name}.log`))) }
  }
  const opus = async () => {
    const viaT3 = await runViaT3({ driverKinds: ['claudeAgent'], model: OPUS, allowAnyDriver: true, name: 'claude', strictApproachLimit: Boolean(o.approach) })
    if (viaT3) return viaT3
    // In the same detached copy, it sees nothing of the other reviewer's work. --restricted drops the caller's settings,
    // hooks and code-running tools, and dontAsk denies anything the git read rules below do not allow.
    const log = fs.openSync(at('claude.log'), 'w')
    const c = spawnSync('claude', ['-p', '--model', OPUS, '--effort', 'high', '--output-format', 'json', '--no-session-persistence', '--json-schema', JSON.stringify(REVIEW),
      '--restricted', '--strict-mcp-config', '--permission-mode', 'dontAsk', '--tools', 'Read,Grep,Glob,Bash',
      '--allowedTools', 'Read,Grep,Glob,Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git rev-parse:*),Bash(git status:*)', '--', prompt],
    { cwd: tree, encoding: 'utf8', maxBuffer: 1 << 28, stdio: ['ignore', 'pipe', log], ...processDeadline })
    fs.closeSync(log)
    const response = parse(c.stdout)
    const result = c.status === 0 && !response?.is_error && usable(response?.structured_output)
    if (o.approach) {
      if (c.error || c.signal || response?.is_error !== true || typeof response.result !== 'string') return { result, timedOut: timedOut(c), limited: false }
      return { result, limited: isApproachLimit(response.result) }
    }
    const error = response?.is_error ? response.result : response ? '' : c.stdout
    return { result, limited: !result && (limit.test(error) || limit.test(read(at('claude.log')))) }
  }
  const primary = o.opusFirst ? await opus() : await codex(MODEL, 'codex')
  let reviewer = o.opusFirst ? 'opus' : 'codex'
  let review = primary
  if (primary.limited) {
    reviewer = o.opusFirst ? 'astra' : 'claude'
    review = o.opusFirst ? await codex(ASTRA, reviewer) : await opus()
  }
  const r = review.result
  if (!r || !treeClean() || !moveTree(tree, idle)) removeTree()
  if (review.timedOut && (o.approach || t3.isAvailable())) {
    // The caller can report failure while a late launcher still owes us a task id.
    process.exitCode = 3
    console.error(o.approach ? `${NAMES[reviewer]} timed out after ${approachTimeout}s: ${dir}` : `no usable review: ${dir}`)
    if (t3.isAvailable()) fs.writeFileSync(at('timed_out'), '3')
    return
  }
  if (!r) die(3, `no usable review${primary.limited ? ` (${o.opusFirst ? 'Opus' : 'Sol'} was over its usage limit, ${reviewer} also failed)` : ''}: ${dir}`)
  if (o.approach) {
    const approach = r.approach.replace(/\r\n?/g, '\n').replace(/^[ \t]*(?:Clean head:|Rounds used:|Follow-ups used:|Resume:|<!-- (?:converge-pr:review|codex-review:history):)/gm, '> $&')
    console.log(JSON.stringify({ head, base, reviewer: NAMES[reviewer], approach }))
  } else console.log(JSON.stringify({ head, base, since, evidence: r.evidence, reviewer: NAMES[reviewer], risky: r.risky, risk: r.risk, counted: r.findings.filter((f) => f.correctness || f.severity !== 'P3').length, findings: r.findings }))
  process.exit(0)
  })().catch((err) => die(3, err?.message || String(err)))
} else {
;(async () => {
// Detached, so a long review outlives the calling shell's timeout; a finished run with the same key only prints again.
const key = `${request} ${JSON.stringify(REVIEW)} ${head} ${base} ${since} ${o.opusFirst ? OPUS : MODEL}${o.approach ? ` approach-v4 timeout=${approachTimeout}` : ''}`
const alive = () => { try { return process.kill(Number(read(at('pid')) || NaN), 0) } catch (e) { return e.code === 'EPERM' } }
// One caller at a time decides whether to start the worker, so two never share its checkout and files. flock, held on
// this process's descriptor after perl exits, is dropped by the kernel when the caller dies, so no lock goes stale.
fs.mkdirSync(dir, { recursive: true })
const lock = acquire(at('lock'))
const same = read(at('key')) === key
if (!same && read(at('pid')) && !read(at('exit')) && alive()) die(2, `another review is running in ${dir}`)
if (!same || read(at('seen')) || (!read(at('exit')) && !alive())) {
  for (const f of ['exit', 'exit.tmp', 'timed_out', 't3.active', 'seen', 'out']) fs.rmSync(at(f), { force: true })
  fs.writeFileSync(at('key'), key)
  const c = spawn('sh', ['-c', 'd=$1; shift; trap ":" INT TERM; "$@" > "$d/out" 2> "$d/log"; echo $? > "$d/exit.tmp"; mv "$d/exit.tmp" "$d/exit"', 'sh', dir, process.execPath, __filename, base, '--now', head, ...(done.length ? ['--done', done.join('\n')] : []), ...(o.approach ? ['--approach', '--approach-timeout', String(approachTimeout)] : o.opusFirst ? ['--opus-first'] : []), ...(since ? ['--since', since] : [])], { cwd: root, detached: true, stdio: 'ignore' })
  fs.writeFileSync(at('pid'), String(c.pid))
  c.unref()
}
const worker = Number(read(at('pid')))
fs.closeSync(lock)
if (t3.isAvailable() && worker > 1) {
  for (const sig of ['SIGINT', 'SIGTERM']) {
    process.once(sig, () => {
      if (!read(at('exit')) && fs.existsSync(at('t3.active'))) try { process.kill(-worker, sig) } catch {}
      process.exit(sig === 'SIGINT' ? 130 : 143)
    })
  }
}
for (const until = Date.now() + Number(o['--wait'] || 540) * 1000; !read(at('exit')); await sleep(2000)) {
  if (read(at('timed_out')) === '3') {
    fs.writeFileSync(at('seen'), 'yes')
    fs.rmSync(at('timed_out'), { force: true })
    die(3, read(at('log')).trim())
  }
  if (!alive()) await sleep(1000) // the exit file lands just after the process ends
  if (!alive() && !read(at('exit'))) fs.writeFileSync(at('exit'), '70')
  else if (Date.now() > until) die(75, `still running; run the same command again to keep waiting (log: ${at('log')})`)
}
const code = Number(read(at('exit')))
if (code !== 0) { fs.writeFileSync(at('seen'), 'yes'); die(code, `${read(at('out')).slice(-1500)}\n${read(at('log')).slice(-2500)}`) }
const out = read(at('out')).trim()
if (o['--pr']) {
  const bodyLock = acquire(path.join(common, 'codex-review-body.lock'))
  const v = JSON.parse(out)
  let handoff = [v]
  process.once('exit', () => printReview(...handoff))
  const pr = JSON.parse(run('gh', ['pr', 'view', o['--pr'], '--json', 'body,headRefOid,baseRefOid']))
  if (pr.headRefOid !== head) die(2, `PR ${o['--pr']} is at ${pr.headRefOid}, not the reviewed ${head}`)
  // The review covers the PR's diff only when base forks from HEAD where the PR's own base does.
  const fork = spawnSync('git', ['merge-base', '--all', pr.baseRefOid, head], { encoding: 'utf8' })
  if (fork.status !== 0 || fork.stdout.trim() !== mergeBase) die(2, `${o._[0]} is not PR ${o['--pr']}'s base ${pr.baseRefOid}: fetch that and pass it`)
  const body = (pr.body || '').replace(/\r/g, '').split('\n')
  const s = body.indexOf(START), end = body.indexOf(END)
  const old = s >= 0 && end > s ? body.slice(s, end + 1).join('\n') : ''
  const historyEnd = old && body[end + 1] === HISTORY ? body.indexOf(HISTORY_END, end + 2) : -1
  const archived = historyEnd > end ? body.slice(end + 2, historyEnd).join('\n') : ''
  const report = [
    `${v.reviewer} reviewed ${head}${since ? ` since ${since}` : ''} against ${base}: ${v.findings.length} findings, ${v.counted} counted${o.last ? '; re-review after the one fix round, so these remain' : ''}.`,
    ...v.evidence.map((e, i) => `Outcome ${i+1}: ${e.replace(/\s+/g, ' ')}`),
    ...v.findings.map((f) => `- [${f.severity}] ${f.correctness ? '[correctness] ' : ''}${f.title} (${f.file}${f.line ? `:${f.line}` : ''})`.replace(/\s+/g, ' '))
  ].join('\n')
  const summary = text => {
    const title = text.match(/^(?:Codex|Claude).* reviewed [0-9a-f]{40} .*?\d+ findings, \d+ counted/m)?.[0]
    const rows = Array.from(text.matchAll(/^- \[(P[0-3])\] (.+)$/gm), ([, severity, finding]) => `> - ${severity} ${finding}`)
    return title && [`> Prior review — ${title}`, ...rows].join('\n')
  }
  const earlier = new Set((archived || old).match(/^> Prior review — .+(?:\n> - .+)*/gm))
  const previous = summary(old)
  if (previous) earlier.add(previous)
  earlier.delete(summary(report))
  const history = [...earlier].join('\n')
  const followUpBlock = since ? [
    `> Follow-up review — ${v.reviewer} reviewed ${head} since ${since} against ${base}: ${v.findings.length} findings, ${v.counted} counted.`,
    ...v.evidence.map((e, i) => `> Outcome ${i + 1}: ${e.replace(/\s+/g, ' ')}`),
    ...v.findings.map((f) => `> - [${f.severity}] ${f.correctness ? '[correctness] ' : ''}${f.title} (${f.file}${f.line ? `:${f.line}` : ''})`.replace(/\s+/g, ' '))
  ].join('\n') : ''
  const priorFollowUpBlocks = Array.from(old.matchAll(/^> Follow-up review — .+(?:\n> (?:Outcome \d+:|-) .+)*/gm), m => m[0])
    .filter(b => b !== followUpBlock)
  const remaining = old.split(/^\*\*Remaining, not fixed here:\*\*$/m)[1]?.split(/^\*\*/m)[0] || ''
  const reviews = [
    ...(old.match(/^Round \d+ at [0-9a-f]{12}: .*? to fix/gm) || []),
    ...Array.from(history.matchAll(/^> Prior review — (.+)$/gm), m => m[1]),
    ...priorFollowUpBlocks.map(b => b.split('\n')[0].replace(/^> Follow-up review — /, ''))
  ]
  const findings = [
    ...Array.from(history.matchAll(/^> - (.+)$/gm), m => m[1]),
    ...priorFollowUpBlocks.flatMap(b => Array.from(b.matchAll(/^> - \[(P[0-3])\] (.+)$/gm), ([, sev, text]) => `${sev} ${text}`)),
    ...Array.from(remaining.matchAll(/^- (\S+ P[0-3] .+)$/gm), m => m[1])
  ]
  handoff = [v, reviews, findings]
  const isAncestor = (a, b) => spawnSync('git', ['merge-base', '--is-ancestor', a, b], { cwd: root }).status === 0
  const countLines = (spec) => run('git', ['diff', '--numstat', '-M', spec, '--', '.', ...SKIP.map((p) => `:(exclude,glob)${p}`)], { cwd: root }).split('\n').reduce((t, l) => t + (Number(l.split('\t')[0]) || 0) + (Number(l.split('\t')[1]) || 0), 0)
  const used = Number(old.match(/^Rounds used: (\d+)/m)?.[1] || 0)
  const followUpCounts = Array.from(old.matchAll(/^Follow-ups used:[ \t]*(\d+) of \d+\.?[ \t]*$/gm), m => Number(m[1]))
  const usedFollowUps = followUpCounts.length ? Math.max(...followUpCounts) : 0
  const cleanLineRe = /^Clean head:[ \t]*(none yet|[0-9a-f]{40})(?: from ([0-9a-f]{40}))?[ \t]*$/gm
  const cleanLines = Array.from(old.matchAll(cleanLineRe))
  const activeClean = cleanLines.length === 1 && cleanLines[0][1] !== 'none yet' ? cleanLines[0][1] : ''
  const activeFork = cleanLines.length === 1 ? (cleanLines[0][2] || '') : ''
  const hasUnresolvedFollowUpOnHead = activeClean !== head && new RegExp(`^> Follow-up review — .* reviewed ${head} since `, 'm').test(old)
  if (since) {
    // Post-clean follow-up path: advance an existing Clean head (with recorded merge base) on small, clean deltas.
    if (!old) die(2, 'post-clean --since --pr requires an existing Clean head with a recorded merge base (from <sha>)')
    if (cleanLines.length > 1) die(2, 'ambiguous Clean head lines in the PR review section')
    const ownerAccepted = new Map(Array.from(body.join('\n').matchAll(/^Clean head:[ \t]*owner-accepted ([0-9a-f]{40})(?: from ([0-9a-f]{40}))?[ \t]*$/gm), m => [m[1], m[2] || '']))
    const hasExactReplay = old.includes(followUpBlock)
    if (hasExactReplay && (activeClean === head ? (!activeFork || activeFork === mergeBase) : v.counted > 0)) {
      // Idempotent replay of an already-recorded follow-up review.
    } else {
      const revokeFollowUp = Boolean(activeClean === head && v.counted > 0 && new RegExp(`^> Follow-up review — .* reviewed ${head} since ${since} `, 'm').test(old))
      let cleanHead = activeClean, cleanFork = activeFork
      if (!revokeFollowUp && ownerAccepted.has(since) && used >= 1 && (!activeClean || (activeClean !== since && isAncestor(activeClean, since)))) {
        const ownerFork = ownerAccepted.get(since) || (cleanLines.length === 1 && cleanLines[0][1] === 'none yet' ? (cleanLines[0][2] || '') : '')
        const laterUnresolved = [
          ...Array.from(old.matchAll(/^Round \d+ at ([0-9a-f]{12}):/gm), m => m[1]),
          ...Array.from(old.matchAll(/^(?!> ).* reviewed ([0-9a-f]{40})(?: since [0-9a-f]{40})? against [0-9a-f]{40}: \d+ findings/gm), m => m[1])
        ].some((rev) => {
          const full = spawnSync('git', ['rev-parse', '--verify', '--end-of-options', `${rev}^{commit}`], { cwd: root, encoding: 'utf8' })
          return full.status !== 0 || !isAncestor(full.stdout.trim(), since)
        })
        if (!laterUnresolved && ownerFork) { cleanHead = since; cleanFork = ownerFork }
      }
      if (!revokeFollowUp) {
        if (!cleanHead || !cleanFork) die(2, 'post-clean --since --pr requires an existing Clean head with a recorded merge base (from <sha>)')
        if (activeClean === head) die(2, `HEAD (${head}) is already the PR's Clean head`)
        if (since !== cleanHead) die(2, `--since must match the PR's Clean head (${cleanHead}), not ${since}`)
        if (since === head) die(2, `HEAD (${head}) is already the PR's Clean head`)
        if (!isAncestor(since, head)) die(2, `Clean head ${since} is not an ancestor of ${head}; a rebased branch needs a full review`)
        if (!isAncestor(cleanFork, mergeBase)) die(2, `PR target changed since Clean head ${since}; a retargeted PR needs a full review`)
        if (hasUnresolvedFollowUpOnHead) {
          die(2, `this head has an unresolved follow-up review; preserve it until the fix is pushed\n${out}`)
        }
        if (usedFollowUps >= FOLLOWUP_MAX_ROUNDS) {
          die(2, `this PR used all ${FOLLOWUP_MAX_ROUNDS} post-clean follow-up reviews; the owner decides what runs next`)
        }
        let deltaSpec = `${since}..${head}`
        if (cleanFork !== mergeBase) {
          const mt = spawnSync('git', ['merge-tree', '--write-tree', since, mergeBase], { cwd: root, encoding: 'utf8' })
          if (mt.status !== 0 || !mt.stdout.trim()) {
            die(2, `merging ${mergeBase.slice(0, 12)} into Clean head ${since.slice(0, 12)} had conflicts; conflict resolutions need a full review or owner acceptance`)
          }
          deltaSpec = `${mt.stdout.trim().split('\n')[0]}..${head}`
        }
        const deltaN = countLines(deltaSpec)
        if (deltaN > FOLLOWUP_MAX_LINES) {
          die(2, `follow-up delta is ${deltaN} non-test lines (limit ${FOLLOWUP_MAX_LINES}); the owner decides what runs next`)
        }
      }
      const approved = !revokeFollowUp && v.counted === 0
      const nextFollowUps = revokeFollowUp ? Math.max(usedFollowUps, 1) : usedFollowUps + 1
      const nextCount = `Follow-ups used: ${nextFollowUps} of ${FOLLOWUP_MAX_ROUNDS}.`
      const endSuffix = `\n${END}`
      let inner = old.endsWith(endSuffix) ? old.slice(0, -endSuffix.length) : old
      if (approved || revokeFollowUp) {
        const replacement = `Clean head: ${approved ? head : 'none yet'} from ${mergeBase}`
        inner = inner.replace(cleanLineRe, () => replacement)
      }
      const followUpCountRe = /^Follow-ups used:[ \t]*\d+ of \d+\.?[ \t]*$/gm
      if (followUpCountRe.test(inner)) {
        inner = inner.replace(followUpCountRe, () => nextCount)
      } else {
        inner = `${inner}\n\n${nextCount}`
      }
      const section = `${inner}\n${followUpBlock}\n${END}`
      const next = [...body.slice(0, s), section, ...body.slice(end + 1)].join('\n')
      fs.writeFileSync(at('body.md'), next)
      run('gh', ['pr', 'edit', o['--pr'], '--body-file', at('body.md')])
      const current = JSON.parse(run('gh', ['pr', 'view', o['--pr'], '--json', 'headRefOid,baseRefOid']))
      if (current.headRefOid !== head || current.baseRefOid !== pr.baseRefOid) die(2, 'PR moved while recording the review')
    }
    fs.closeSync(bodyLock)
  } else {
  // The small path is one review and one re-review of a fixed head; the count stops converge-pr from starting over.
  // Only this script's line names a full reviewed SHA and base; printing the first review again does not count twice.
  const prev = old.match(/^(?!> ).* reviewed ([0-9a-f]{40})(?: since [0-9a-f]{40})? against [0-9a-f]{40}: \d+ findings/m)?.[1]
  if (hasUnresolvedFollowUpOnHead) die(2, `this head has an unresolved follow-up review; preserve it until the fix is pushed\n${out}`)
  if (!used && /^- (?:\[P[0-3]\] \[correctness\] |\S+ P[0-3] .+: \[correctness\] )/m.test(old)) die(2, 'an earlier correctness finding needs converge-pr on this PR')
  if (used && !prev) die(2, 'this PR already has a workflow review; the owner decides what runs next')
  const again = !o.last && used === 1 && prev === head
  const prior = old.match(/^Clean head: (none yet|[0-9a-f]{40})(?: from ([0-9a-f]{40}))?$/m)
  const cleanBefore = prior?.[1] === head
  const changedDiff = prev === head && !since && prior?.[2] && prior[2] !== mergeBase
  const revoke = used >= 2 && prev === head && (cleanBefore || changedDiff)
  if ((used >= 2 && !revoke) || (o.last && !revoke && (used !== 1 || !prev || prev === head))) die(2, used >= 2 ? 'this PR used both small-change reviews; the owner decides what runs next' : '--last re-reviews a fixed head once, after this script\'s first review')
  const n = countLines(`${base}...${head}`)
  const needsClosure = v.findings.some((f) => f.correctness)
  const small = n <= SMALL_LINES && !v.risky && !needsClosure
  // The re-review ends the small path: what is left is listed as remaining, and P0, P1 or any correctness risk keeps the head unclean.
  const blocks = o.last || revoke ? v.findings.some((f) => f.severity <= 'P1' || f.correctness) : v.counted > 0
  if (revoke && !(blocks || !small || changedDiff)) die(2, 'this PR used both small-change reviews; the owner decides what runs next')
  // A PR that leaves the small path keeps its count, so converge-pr hands it back instead of starting over.
  const why = v.risky ? String(v.risk || '').replace(/\s+/g, ' ').trim() : needsClosure ? 'correctness needs independent verification' : ''
  const size = [!small && `Not small (${n} non-test lines${why ? `; ${why}` : ''}): ${used ? 'the owner decides what runs next' : 'it needs converge-pr'}.`, (small || used) && `Rounds used: ${again || revoke ? used : used + 1} of 3.`, usedFollowUps && `Follow-ups used: ${usedFollowUps} of ${FOLLOWUP_MAX_ROUNDS}.`].filter(Boolean)
  const approved = !blocks && !since && small
  const active = [START, '### Review', '', report, ...size, `Clean head: ${approved ? head : 'none yet'} from ${mergeBase}`]
  const section = [...active, END].join('\n')
  const replay = old === section || old === [...active, ...earlier, END].join('\n')
  if (prev === head && !replay && !cleanBefore && !changedDiff) {
    die(2, `this head has an unresolved review; preserve it until the fix is pushed\n${out}`)
  }
  const archivedFollowUps = priorFollowUpBlocks.map((b) => {
    const title = b.split('\n')[0].replace(/^> Follow-up review — /, '')
    const rows = Array.from(b.matchAll(/^> - \[(P[0-3])\] (.+)$/gm), ([, sev, text]) => `> - ${sev} ${text}`)
    return [`> Prior review — ${title}`, ...rows].join('\n')
  })
  for (const af of archivedFollowUps) earlier.add(af)
  const mergedHistory = [...earlier].join('\n')
  if (old !== section) {
    const next = old ? [...body.slice(0, s), section, ...(mergedHistory ? [HISTORY, mergedHistory, HISTORY_END] : []),
      ...body.slice(Math.max(end, historyEnd) + 1)].join('\n') : `${body.join('\n')}\n\n${section}\n`
    fs.writeFileSync(at('body.md'), next)
    run('gh', ['pr', 'edit', o['--pr'], '--body-file', at('body.md')])
  }
  // A second body write could erase a concurrent edit. The checker validates the recorded merge base.
  const current = JSON.parse(run('gh', ['pr', 'view', o['--pr'], '--json', 'headRefOid,baseRefOid']))
  if (current.headRefOid !== head || current.baseRefOid !== pr.baseRefOid) die(2, 'PR moved while recording the review')
  fs.closeSync(bodyLock)
  }
} else if (since) printReview(JSON.parse(out))
else console.log(out)
})().catch((err) => die(2, err?.message || String(err)))
}

function printReview(v, reviews = [], findings = []) {
  const scope = since ? `Changes since ${since.slice(0, 12)}` : 'Whole PR'
  const cell = text => text.replace(/\s+/g, ' ').replace(/[&<>|`\\[\]*~_]/g, c => `&#${c.charCodeAt(0)};`)
  const rows = v.findings.map((f, i) => `| ${i + 1} ${f.severity} ${cell(f.title)} | Open | Unresolved |`)
  const prior = findings.map((f, i) => `| Prior ${i + 1} ${cell(f)} | Open | Unresolved |`)
  const beforeReply = 'Send the completed handoff in chat before each hand-back or request for acceptance or another review. Include the last whole-PR review, later commits and open findings. Count repeats and update statuses and verdicts first.'
  const handoff = ['**Independent reviewer status**', `- ${scope} at ${v.head.slice(0, 12)} — ${v.reviewer} (${rows.length} findings)`,
    ...reviews.map(r => `- Prior review — ${cell(r)}`), '',
    '| Finding | Status | Was it right? |', '| --- | --- | --- |', ...prior, ...(rows.length || prior.length ? rows : ['| No findings | — | — |'])].join('\n')
  fs.writeFileSync(1, JSON.stringify({ beforeReply, handoff, ...v }) + '\n')
}
