#!/usr/bin/env node
// codex-review <base> [--done <outcomes>] [--approach | --opus-first] [--profile <name>] [--models <list>] [--since <sha>] [--pr <n> [--last]] [--wait <sec>]
// Review the pushed, clean HEAD with models.json's reviewPrimary or, with --opus-first, reviewRisky (or the active
// --profile / AGENT_WORKFLOWS_PROFILE overrides). Only usage limits trigger a fallback along reviewFallback.
// --models <list> and AGENT_WORKFLOWS_ALLOWED_MODELS restrict and reroute the review chain to the allowed models
// (intersected when both are set), with no fallback outside the allowlist.
// Prints {head, base, since, evidence, reviewer, risky, risk, counted, findings};
// --approach checks a clean local commit with reviewRisky (quota-only fallback to the last reviewFallback model) and
// prints {head, base, reviewer, approach}. --since and --pr also include handoff and beforeReply;
// reviewer names the one that ran, and counted leaves out only non-correctness P3s. --since reviews only what changed after that commit.
// --pr (base must be the PR's) writes the result into the PR body's review section; a small, low-risk change gets a
// Clean head line naming HEAD only when nothing counts, or with --last (the one re-review, on the fixed head) when no
// P0, P1 or correctness finding is left. With --since <clean head> --pr <n> on a PR that already has a Clean head
// with a recorded merge base, clean follow-ups (<=200 cumulative non-test lines) advance Clean head in place
// without spending the 2-blocker repair budget (including terminal verification of a fix). Follow-ups may merge the
// PR's base: only what the conflict resolution changed from Git's own merge is reviewed and counted.
// Exit 75: still running, run the same command again; 3: no usable review; 2: refused.
const fs = require('node:fs')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')
const t3 = require(path.join(__dirname, 't3-delegate.js'))
const policy = require(path.join(__dirname, 'policy.js'))

const die = (code, msg) => { process.stderr.write(`${msg}\n`); process.exit(code) }
// The chain's drivers are fixed (Codex, then Claude, then Codex); models.json picks each model.
const { reviewPrimary, reviewRisky, reviewFallback: [CLAUDE_KEY, LAST_KEY] } = t3.ROLES
const PRIMARY = t3.MODELS[reviewPrimary], RISKY = t3.MODELS[reviewRisky], CLAUDE = t3.MODELS[CLAUDE_KEY], LAST = t3.MODELS[LAST_KEY]
if ([PRIMARY, RISKY, CLAUDE, LAST].map((m) => m?.driver).join() !== 'codex,claudeAgent,claudeAgent,codex') die(2, 'models.json: reviewPrimary, reviewRisky and reviewFallback must be Codex, Claude and [Claude, Codex] models')
const nick = (key) => key[0].toUpperCase() + key.slice(1)
const NAMES = {
  astra: `Codex (${LAST.id}, ${LAST.effort}, ${nick(reviewRisky)} was over its usage limit)`,
  bothAstra: `Codex (${LAST.id}, ${LAST.effort}, ${nick(reviewPrimary)} and ${nick(CLAUDE_KEY)} were over their usage limits)`,
  codex: `Codex (${PRIMARY.id}, ${PRIMARY.effort})`,
  opus: `${RISKY.label} (${RISKY.effort})`,
  claude: `${CLAUDE.label} (${CLAUDE.effort}; Codex was over its usage limit)`
}
const models = new Map([[NAMES.codex, PRIMARY.id], [NAMES.astra, LAST.id], [NAMES.bothAstra, LAST.id], [NAMES.opus, RISKY.id], [NAMES.claude, CLAUDE.id]])
const SMALL_LINES = policy.SMALL_LINES, FOLLOWUP_MAX_LINES = 200, FOLLOWUP_MAX_ROUNDS = 2
// Fixed patterns, not a model's choice, decide what is not counted: tests, fixtures, snapshots, lockfiles, generated files.
const SKIP = ['test', 'tests', '__tests__', 'testdata', 'fixtures', '__snapshots__', 'generated'].map((d) => `**/${d}/**`).concat(
  ['*_test.*', '*.test.*', '*.spec.*', 'test_*.py', '*Test.*', '*Tests.*', '*.snap', '*.lock', '*.lockb', 'package-lock.json', 'pnpm-lock.yaml', 'go.sum', '*.pb.go', '*_pb2.py', '*.gen.*', '*.generated.*', '*_generated.*', '*.min.js'].map((f) => `**/${f}`))
const START = '<!-- converge-pr:review:start -->', END = '<!-- converge-pr:review:end -->'
const HISTORY = '<!-- codex-review:history:start -->', HISTORY_END = '<!-- codex-review:history:end -->'
const run = (cmd, args, opts = {}) => {
  const r = spawnSync(cmd, args, { encoding: 'utf8', maxBuffer: 1 << 28, ...opts })
  if (r.status !== 0) die(2, `${cmd} ${args.join(' ')} failed: ${(r.stderr || r.error || '').toString().trim()}`)
  return r.stdout.trim()
}
const git = (...a) => run('git', a)
const read = (f) => { try { return fs.readFileSync(f, 'utf8') } catch { return '' } }
const originHost = () => {
  if (process.env.GH_HOST) return ''
  const r = spawnSync('git', ['remote', 'get-url', 'origin'], { encoding: 'utf8' })
  if (r.status !== 0) return ''
  const u = r.stdout.trim()
  const https = u.match(/^https?:\/\/(?:[^@/\s]+@)?([^:/\s]+)(?::\d+)?\//)?.[1]
  if (https) return https
  const sshHost = u.match(/^ssh:\/\/(?:[^@/\s]+@)?([^:/\s]+)(?::\d+)?\//)?.[1] || u.match(/^[^@/\s]+@([^:/\s]+):/)?.[1] || ''
  if (!sshHost) return ''
  const resolved = spawnSync('ssh', ['-G', sshHost], { encoding: 'utf8' }).stdout?.match(/^hostname\s+(\S+)$/mi)?.[1] || sshHost
  const host = resolved === 'ssh.github.com' ? 'github.com' : resolved
  return host.includes('.') ? host : ''
}
const prApiTarget = (ref) => {
  const url = String(ref || '').match(/^https:\/\/([^/]+)\/([^/]+)\/([^/]+)\/pull\/(\d+)(?:[/?#]|$)/)
  if (url) return { host: url[1], path: `repos/${url[2]}/${url[3]}/pulls/${url[4]}` }
  if (/^\d+$/.test(String(ref || ''))) return { host: originHost(), path: `repos/{owner}/{repo}/pulls/${ref}` }
  die(2, `invalid PR identifier: ${ref}`)
}
const ghHostArgs = (host) => (host ? ['--hostname', host] : [])
const readPrRest = (ref, { bestEffort = false } = {}) => {
  const { host, path: apiPath } = prApiTarget(ref)
  const args = ['api', ...ghHostArgs(host), apiPath, '--jq', '{body: (.body // ""), headRefOid: .head.sha, baseRefOid: .base.sha, stacked: (.base.ref != .base.repo.default_branch)}']
  if (bestEffort) {
    const r = spawnSync('gh', args, { encoding: 'utf8', maxBuffer: 1 << 28 })
    if (r.status !== 0) return null
    try { return JSON.parse(r.stdout) } catch { return null }
  }
  return JSON.parse(run('gh', args))
}
const writePrBodyRest = (ref, bodyFile) => {
  const { host, path: apiPath } = prApiTarget(ref)
  run('gh', ['api', ...ghHostArgs(host), '-X', 'PATCH', apiPath, '--input', '-'], {
    input: JSON.stringify({ body: fs.readFileSync(bodyFile, 'utf8') }),
  })
}
const { setTimeout: sleep } = require('node:timers/promises')
function acquire(file, mode = 'exclusive') {
  const lock = fs.openSync(file, 'a')
  const flags = mode === 'shared' ? 'LOCK_SH' : mode === 'tryExclusive' ? 'LOCK_EX | LOCK_NB' : 'LOCK_EX'
  const held = spawnSync('perl', ['-MFcntl=:flock', '-e', `flock(STDIN, ${flags}) or do { exit 75 if $!{EWOULDBLOCK}; die "flock: $!\\n" }`], { stdio: [lock, 'ignore', 'inherit'] })
  if (mode === 'tryExclusive' && held.status === 75) { fs.closeSync(lock); return null }
  if (held.status !== 0) die(2, `could not lock ${file}${held.error ? `: ${held.error.message}` : ''}`)
  return lock
}

const o = { _: [] }
for (let a = process.argv.slice(2), i = 0; i < a.length; i++) {
  if (['--since', '--pr', '--wait', '--now', '--done', '--non-goals', '--approach-timeout', '--prior-blockers', '--models', '--profile'].includes(a[i])) o[a[i]] = a[++i] ?? die(2, `${a[i - 1]} needs a value`)
  else if (a[i] === '--approach') o.approach = true
  else if (a[i] === '--opus-first') o.opusFirst = true
  else if (a[i] === '--last') o.last = true
  else o._.push(a[i])
}
if (o._.length !== 1) die(2, 'usage: codex-review <base> [--approach --done <brief> [--approach-timeout <sec>] | --opus-first] [--profile <name>] [--models <list>] [--since <sha>] [--pr <n> [--last]] [--non-goals <text>] [--wait <sec>]')
const rawWait = '--wait' in o ? (String(o['--wait']).trim() ? Number(o['--wait']) : NaN) : 540
if (!Number.isFinite(rawWait) || rawWait < 0) die(2, `invalid --wait: ${o['--wait']}`)
if ('--pr' in o) prApiTarget(o['--pr'])
if ('--prior-blockers' in o && !o['--now']) die(2, '--prior-blockers is internal')

const done = (o['--done'] || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean)
const nonGoals = (o['--non-goals'] || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean)
const approachTimeout = Number(o['--approach-timeout'] ?? 300)
if ('--approach-timeout' in o && (!o.approach || !Number.isInteger(approachTimeout) || approachTimeout < 1 || approachTimeout > 10800)) {
  die(2, '--approach-timeout requires --approach and a whole number of seconds from 1 to 10800')
}
if (o.approach) {
  if (!done.length || '--pr' in o || '--since' in o || o.last) die(2, '--approach requires --done and cannot record or re-review a PR')
  o.opusFirst = true
}
const profileSpec = '--profile' in o ? o['--profile'] : undefined
const profile = t3.resolveProfile(profileSpec)
if (profile.active && profile.error) die(2, profile.error)
const modelsSpec = '--models' in o ? o['--models'] : undefined
const allowed = t3.effectiveAllowedModels(modelsSpec)
if (allowed.active && allowed.error) die(2, allowed.error)
const uniqueModels = (xs) => xs.filter((m, i) => m && xs.findIndex((x) => x?.id === m.id) === i)
const profPrimary = t3.findModel(profile.roles.reviewPrimary)
const profRisky = t3.findModel(profile.roles.reviewRisky)
const profFallbacks = (profile.roles.reviewFallback || []).map((k) => t3.findModel(k)).filter(Boolean)
const defaultChain = o.opusFirst
  ? uniqueModels([profRisky, ...profFallbacks])
  : uniqueModels([profPrimary, ...profFallbacks])
const chain = t3.filterChain(defaultChain, allowed)
if (!chain.length) die(2, 'no allowed review models available')
const startupRefusal = t3.modelRefusal(chain[0].id, process.env, modelsSpec)
if (startupRefusal) die(2, startupRefusal)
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
const isAncestor = (a, b) => spawnSync('git', ['merge-base', '--is-ancestor', a, b], { cwd: root }).status === 0
// The [from, to] diffs, oldest first, holding every change made on the branch after `from`: its own commits, and for a
// merge of the base what the resolution changed from Git's automatic merge, listed even when a conflict kept Git's result
// because review_record.py still asks for its review. `refusal` says why the range has none.
const followUpDiffs = (from) => {
  const diffs = []
  let end = head, first = head, merged = false
  for (const line of git('rev-list', '--first-parent', '--parents', `${from}..${head}`).split('\n').filter(Boolean)) {
    const [commit, side, upstream, ...more] = line.split(' ')
    if (upstream) {
      if (spawnSync('git', ['config', '--get-regexp', '^merge\\..*\\.driver$'], { cwd: root }).status === 0) return { refusal: `custom merge drivers are configured here and CI has none, so merge ${commit.slice(0, 12)} cannot be checked; use a clone without them, a full review or owner acceptance` }
      const localAttrs = read(git('rev-parse', '--path-format=absolute', '--git-path', 'info/attributes'))
      if (localAttrs.split(/\r?\n/).some((l) => {
        const t = l.trim()
        if (!t || t.startsWith('#')) return false
        const attrs = t.replace(/^(?:"(?:\\.|[^"])*"|\S+)/, '')
        return /(?:^|\s)[!-]?(?:merge(?:=|\s|$)|binary(?:\s|$))/.test(attrs)
      })) {
        return { refusal: `local info/attributes configures merge rules that CI does not have, so merge ${commit.slice(0, 12)} cannot be checked; remove them, use a full review or owner acceptance` }
      }
      if (more.length || !isAncestor(upstream, mergeBase)) return { refusal: `merge ${commit.slice(0, 12)} since Clean head ${from} brings in commits that are not on the PR's base; it needs a full review or owner acceptance` }
      const merge = spawnSync('git', [
        '-c', 'merge.default=text', '-c', 'merge.renormalize=false',
        '-c', 'merge.renames=true', '-c', 'merge.directoryRenames=conflict',
        '-c', 'merge.conflictStyle=merge', '-c', 'core.attributesFile=/dev/null',
        '-c', 'core.quotePath=true', `--attr-source=${side}`,
        'merge-tree', '--write-tree', '--name-only', side, upstream,
      ], { cwd: root, encoding: 'utf8', maxBuffer: 1 << 28 })
      if (merge.status !== 0 && merge.status !== 1) die(2, `git merge-tree ${side} ${upstream} failed: ${(merge.stderr || merge.error || '').toString().trim()}`)
      const [automatic, ...conflicted] = merge.stdout.split('\n\n')[0].trim().split('\n')
      if (commit !== end) diffs.unshift({ from: commit, to: end })
      if (merge.status || automatic !== git('rev-parse', `${commit}^{tree}`)) diffs.unshift({ from: automatic, to: commit, merge: true, conflicted })
      end = side
      merged = true
    }
    first = side
  }
  if (first !== from) return { refusal: `Clean head ${from} is not on the first-parent history of ${head}; a full review is needed` }
  if (end !== from) diffs.unshift({ from, to: end })
  return { diffs, merged }
}
const followUp = since && isAncestor(since, head) ? followUpDiffs(since) : {}
if (o['--pr'] && !o['--now']) {
  if (since && !isAncestor(since, head)) die(2, `Clean head ${since} is not an ancestor of ${head}; a rebased branch needs a full review`)
  if (followUp.refusal) die(2, followUp.refusal)
  if (followUp.diffs && since !== head && !followUp.diffs.length) die(2, `only plain merges of the base since ${since}; there is nothing to review`)
}
// The review covers the PR's diff only when base forks from HEAD where the PR's own base does. Commits merged into a
// stacked PR come from a parent branch that has no review of its own yet, so review_record.py refuses them too.
const requirePrBase = (pr) => {
  const fork = spawnSync('git', ['merge-base', '--all', pr.baseRefOid, head], { encoding: 'utf8' })
  if (fork.status !== 0 || fork.stdout.trim() !== mergeBase) die(2, `${o._[0]} is not PR ${o['--pr']}'s base ${pr.baseRefOid}: fetch that and pass it`)
  if (followUp.merged && pr.stacked) die(2, `PR ${o['--pr']} does not target the default branch, so merges since Clean head ${since} need a full review or owner acceptance`)
}
const extractUnresolvedFollowUps = (section, sinceSha) => {
  const blocks = Array.from(section.matchAll(/^> Follow-up review — .+(?:\n> (?:Outcome \d+:|-) .+)*/gm), m => m[0])
  const heads = [], findings = []
  for (const b of blocks) {
    const m = b.match(/^> Follow-up review — .* reviewed ([0-9a-f]{40}) since ([0-9a-f]{40}) /)
    if (!m || m[2] !== sinceSha) continue
    const items = Array.from(b.matchAll(/^> - \[(P[0-3])\] (.+)$/gm))
      .filter(([, sev]) => sev === 'P0' || sev === 'P1')
      .map(([, sev, text]) => `[${sev}] ${text}`)
    if (items.length) {
      heads.push(m[1])
      findings.push(...items)
    }
  }
  return { heads: [...new Set(heads)], findings: [...new Set(findings)] }
}
const readReviewSection = (bodyText) => {
  const lines = (bodyText || '').replace(/\r/g, '').split('\n')
  const s = lines.indexOf(START), e = lines.indexOf(END)
  return s >= 0 && e > s ? lines.slice(s, e + 1).join('\n') : ''
}
let promptPriorBlockers = []
if (o['--now']) {
  try {
    const parsed = o['--prior-blockers'] ? JSON.parse(o['--prior-blockers']) : []
    if (Array.isArray(parsed)) promptPriorBlockers = parsed.filter(s => typeof s === 'string' && s.trim())
  } catch {}
} else if (o['--pr'] && since) {
  // Best-effort REST read before launching the worker so unresolved follow-up blockers are checked explicitly.
  const pre = readPrRest(o['--pr'], { bestEffort: !followUp.merged })
  if (pre) {
    if (followUp.merged) requirePrBase(pre)
    promptPriorBlockers = extractUnresolvedFollowUps(readReviewSection(pre.body || ''), since).findings
  }
}
const common = git('rev-parse', '--path-format=absolute', '--git-common-dir')
const request = (done.length || nonGoals.length || promptPriorBlockers.length)
  ? require('node:crypto').createHash('sha256').update(JSON.stringify(nonGoals.length ? [done, promptPriorBlockers, nonGoals] : [done, promptPriorBlockers])).digest('hex')
  : ''
const scopeTag = [
  allowed.active ? allowed.canonical : '',
  profile.active ? `profile=${profile.name}` : '',
].filter(Boolean).join('|')
const scopeHash = scopeTag
  ? require('node:crypto').createHash('sha256').update(scopeTag).digest('hex').slice(0, 8)
  : ''
const dirBase = o.approach ? 'approach-review' : o.opusFirst ? 'opus-review' : 'codex-review'
const dir = path.join(common, scopeHash ? `${dirBase}-${scopeHash}` : dirBase, [head, base, since, request].filter(Boolean).map((s) => s.slice(0, 12)).join('-'))
const at = (f) => path.join(dir, f)

const str = { type: 'string' }
const FINDING = {
  type: 'object',
  additionalProperties: false,
  required: ['correctness', 'severity', 'file', 'line', 'title', 'scenario'],
  properties: {
    correctness: { type: 'boolean' },
    severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] },
    file: str,
    line: { type: 'number' },
    title: str,
    scenario: str,
    origin: { type: 'string', enum: ['introduced', 'newly-reached', 'breaks-outcome', 'unrelated-pre-existing'] },
    faults: { type: 'number' },
    evidence_rung: { type: 'number' },
    contradicts_non_goal: { type: 'boolean' },
    adds: str,
  },
}
const REVIEW = o.approach
  ? { type: 'object', additionalProperties: false, required: ['head', 'approach'], properties: { head: str, approach: str } }
  : {
      type: 'object',
      additionalProperties: false,
      required: ['head', 'risky', 'risk', 'findings'],
      properties: {
        head: str,
        risky: { type: 'boolean' },
        risk: str,
        design_verdict: { type: 'string', enum: ['keep', 'redesign'] },
        design_reason: str,
        findings: { type: 'array', items: FINDING },
      },
    }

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
        .then((rs) => {
          const unsettled = rs.some((r) => r.status !== 'fulfilled' || r.value === false) || fs.existsSync(at('unsettled'))
          if (!unsettled) removeTree()
        })
        .finally(() => { process.exit(sig === 'SIGINT' ? 130 : 143) })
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
${since ? `${followUp.merged && followUp.diffs.length ? `This verifies follow-ups to the reviewed commit ${since}. The branch has merged its base since; commits that came from the base are not under review. Read these diffs, oldest first, with git diff ${base}...HEAD for context, and report only what they broke or left wrong:
${followUp.diffs.map((d) => `git diff ${d.from} ${d.to}${d.merge ? `  # conflict resolution in merge ${d.to.slice(0, 12)}: from Git's automatic merge, conflict markers included, to what was committed; conflicted files: ${d.conflicted.join(', ') || 'none listed'}` : '  # commits on the branch'}`).join('\n')}
For each resolution, check that the changes from both sides survive and still work together. A conflicted file missing from its diff was committed as Git left it, such as a file one side deleted; compare it with both parents of the merge.` : `This verifies fixes. Read git diff ${since}..HEAD, with git diff ${base}...HEAD for context, and report only what ${since}..HEAD broke or left wrong.`}${promptPriorBlockers.length ? `\nEarlier follow-up review(s) since ${since} reported unresolved blocking findings: ${JSON.stringify(promptPriorBlockers)}\nVerify each one against ${head}; if any remains unfixed or regressed, report it as a correctness finding.` : ''}` : `Read git diff ${base}...HEAD and the code around it.`}
${done.length ? `Current requested outcomes, in order: ${JSON.stringify(done)}
Return exactly ${done.length} short public evidence strings (no private data or logs), one per line in order, citing code or checks at this head. Report missing or contradicted outcomes as findings. An intentional behavior change requested here is not a regression. Check that tests, fixtures and snapshots still enforce it. A changed expectation alone proves nothing. Keep optional simplifications advisory (P3).` : ''}
${nonGoals.length ? `Explicit non-goals (out of scope for this change): ${JSON.stringify(nonGoals)}` : ''}
Follow this repository's AGENTS.md or CLAUDE.md where it says how to judge a change.
Blocking bar (proof-first): grade P0 (crash, data loss, security/privacy breach, protocol/anticheat violation) or P1 (wrong behavior normal users/callers hit) ONLY if ALL four hold:
1. origin is "introduced" (new bug or missing normal-lifecycle hook such as death/teardown/reset/clear), "newly-reached", or "breaks-outcome" (an existing defect on the touched path that directly breaks one of THIS change's stated outcomes). Unrelated pre-existing defects are "unrelated-pre-existing" and P3 at most.
2. faults is 0 (normal operation, including normal user actions, server batches, lifecycle transitions, or account/size limits) or 1 (single realistic failure). Compound multi-fault chains (e.g. crash mid-operation + corrupt disk, or concurrent I/O error + restart + manual edit) MUST be labeled faults >= 2 and graded P2 at most.
3. evidence_rung is at least 3 (concrete step-by-step trace through real code lines or missing hook compared with sibling handlers on the same path) or 4 (test/repro). Unproved invariants or hypothetical future callers without a real trigger are dropped or P3 (rung <= 2).
4. It does NOT contradict any listed non-goal (if it does, set contradicts_non_goal: true and grade P3).
Proportionality (design_verdict): return "keep" (proportionate to the outcomes) or "redesign" (disproportionately adds a heavy new state-machine/presenter layer or abstraction when targeted fixes on existing owners would meet the outcomes), with a brief design_reason. A focused diff with a real bug is "keep" with that bug as P1.
For each finding, set adds to the smallest fix mechanism (e.g. "5-line branch fix", "new persisted file", "new mutex") and correctness to true only for genuine behavior defects (false for style/unrelated pre-existing). Fit the caller, trigger and effect in a public title of at most 120 characters. No findings is a valid answer.
Return head: the full HEAD SHA you reviewed. findings: severity, file relative to the repository root, line (0 if none), title, scenario (who hits it, trigger, effect, trace), correctness, origin, faults, evidence_rung, contradicts_non_goal, and adds. risky: true only if the whole change (git diff ${base}...HEAD) changes concurrency, persistence, a protocol, security, data ownership or a public contract (an API, schema, CLI, config key or file format others rely on), adds or changes a runtime dependency, or re-derives data another component already serves; false for ordinary edits; risk: which, in a few words, or "none".`
  const strictSchema = (v) => {
    if (!v || typeof v !== 'object') return v
    if (v.type === 'array') return { ...v, items: strictSchema(v.items) }
    if (v.type !== 'object') return v
    const properties = Object.fromEntries(Object.entries(v.properties || {}).map(([k, val]) => [k, strictSchema(val)]))
    return { ...v, additionalProperties: false, properties, required: Object.keys(properties) }
  }
  fs.writeFileSync(at('prompt.md'), prompt)
  fs.writeFileSync(at('schema.json'), JSON.stringify(strictSchema(REVIEW)))
  // An empty, prose or wrong-commit answer is no review.
  const usable = (v) => {
    if (v?.head !== head) return null
    if (o.approach) return typeof v.approach === 'string' && v.approach.trim() ? v : null
    return typeof v.risky === 'boolean' && (!done.length || (Array.isArray(v.evidence) && v.evidence.length === done.length && v.evidence.every(e => typeof e === 'string' && e.trim()))) && Array.isArray(v.findings) && v.findings.every((f) => typeof f?.correctness === 'boolean') ? v : null
  }
  const parse = (text) => { try { return JSON.parse(text) } catch { return null } }
  const limit = /usage limit|rate.?limit|too many requests|\b429\b|hit your .*limit/i
  const isClaudeUsageLimit = t3.isClaudeUsageLimit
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
  const recordUnsettled = (taskId = '') => {
    fs.writeFileSync(at('unsettled'), JSON.stringify({ taskId }))
  }
  const runViaT3 = async (m, name) => {
    const caps = await getT3Caps()
    const claude = m.driver === 'claudeAgent'
    const target = caps && t3.resolveTarget(caps, { driverKinds: [m.driver], model: m.id, effort: m.effort, allowAnyDriver: claude })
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
        title: `${o.approach ? 'Approach check' : 'Review'} ${head.slice(0, 7)} (${m.id})`,
        cwd: tree,
        readOnly: true,
        // Safe only here because codex-review runs inside its own detached git worktree and checks treeClean() + parent status.
        allowSharedFallback: true,
        allowedModels: modelsSpec,
        timeoutMs: processDeadline.timeout,
        validate: (v) => Boolean(usable(v)),
        onCancelRegister: (cancel) => {
          activeCancels.add(cancel)
          return () => activeCancels.delete(cancel)
        },
        onLateCancel: ({ settled, taskId }) => {
          if (!settled) recordUnsettled(taskId)
          else if (!exiting) removeTree()
        },
      })
    } finally {
      fs.rmSync(at('t3.active'), { force: true })
    }
    if (res.settled === false && (res.taskId || !res.timedOut)) recordUnsettled(res.taskId || '')
    if (res.isolation === 'shared-fallback') {
      console.error(`t3-delegate: worktree isolation unavailable in non-git parent workspace; ran in detached review tree ${tree}`)
    }
    const logLines = [
      `t3-delegate: provider=${target.providerInstanceId} model=${target.model} options=${JSON.stringify(target.options)} isolation=${res.isolation || ''}`,
      `taskId=${res.taskId || ''} status=${res.status || ''} ok=${res.ok} settled=${res.settled}`,
      res.error ? `error=${res.error}` : '',
      res.text ? `--- summary ---\n${res.text}` : '',
    ].filter(Boolean).join('\n') + '\n'
    fs.writeFileSync(at(`${name}.log`), logLines)
    // A T3 child can still reach the original checkout by absolute path.
    const parent = spawnSync('git', ['-C', root, 'status', '--porcelain=v2', '--branch', '--untracked-files=all', '--ignore-submodules=none'], { encoding: 'utf8' })
    if (!treeClean() || parent.status !== 0 || !parent.stdout.startsWith(`# branch.oid ${head}\n`) || /^[^#]/m.test(parent.stdout)) {
      return { result: null, timedOut: res.timedOut, limited: false, unsettled: res.settled === false }
    }
    if (res.status === 'refused') {
      return { result: null, timedOut: false, limited: false, refused: res.error || 'model refused', unsettled: false }
    }
    if (res.ok && res.result) {
      const executed = res.raw?.executedModel || res.raw?.model || target.model
      const execRefusal = t3.modelRefusal(executed, process.env, modelsSpec)
      if (execRefusal) {
        return { result: null, timedOut: false, limited: false, refused: execRefusal, unsettled: false }
      }
      fs.writeFileSync(answer, JSON.stringify(res.result))
      return { result: res.result, model: executed, timedOut: false, limited: false, unsettled: false }
    }
    const limited = !res.timedOut && res.status !== 'completed' && res.settled !== false && (claude
      ? ['failed', 'error'].includes(res.status) && isClaudeUsageLimit(res.text || res.error)
      : limit.test(res.text || res.error || ''))
    return { result: null, timedOut: Boolean(res.timedOut), limited, unsettled: res.settled === false }
  }
  // The first model was checked at startup; this stops a fallback to a disallowed one.
  const refuse = (m, name) => {
    const refused = t3.modelRefusal(m.id, process.env, modelsSpec)
    if (refused) fs.writeFileSync(at(`${name}.log`), `${refused}\n`)
    return refused && { result: null, timedOut: false, limited: false, refused }
  }
  const codex = async (m, name) => {
    const refused = refuse(m, name)
    if (refused) return refused
    const viaT3 = await runViaT3(m, name)
    if (viaT3) return viaT3
    const answer = at(`${name}.json`)
    fs.rmSync(answer, { force: true })
    const log = fs.openSync(at(`${name}.log`), 'w')
    const c = spawnSync('codex', ['exec', '--ephemeral', '--sandbox', 'read-only', '-m', m.id, '-c', `model_reasoning_effort="${m.effort}"`, '-C', tree, '--output-schema', at('schema.json'), '-o', answer, '--', prompt],
      { stdio: ['ignore', 'ignore', log], ...processDeadline })
    fs.closeSync(log)
    const result = c.status === 0 ? usable(parse(read(answer))) : null
    return { result, timedOut: timedOut(c), limited: !result && limit.test(read(at(`${name}.log`))) }
  }
  const opus = async (m) => {
    const refused = refuse(m, 'claude')
    if (refused) return refused
    const viaT3 = await runViaT3(m, 'claude')
    if (viaT3) return viaT3
    // In the same detached copy, it sees nothing of the other reviewer's work. --restricted drops the caller's settings,
    // hooks and code-running tools, and dontAsk denies anything the git read rules below do not allow.
    const log = fs.openSync(at('claude.log'), 'w')
    const c = spawnSync('claude', ['-p', '--model', m.id, '--effort', m.effort, '--output-format', 'json', '--no-session-persistence', '--json-schema', JSON.stringify(REVIEW),
      '--restricted', '--strict-mcp-config', '--permission-mode', 'dontAsk', '--tools', 'Read,Grep,Glob,Bash',
      '--allowedTools', 'Read,Grep,Glob,Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git rev-parse:*),Bash(git status:*)', '--', prompt],
    { cwd: tree, encoding: 'utf8', maxBuffer: 1 << 28, stdio: ['ignore', 'pipe', log], ...processDeadline })
    fs.closeSync(log)
    const response = parse(c.stdout)
    const result = c.status === 0 && !response?.is_error && usable(response?.structured_output)
    const limited = !c.error && !c.signal && response?.is_error === true && isClaudeUsageLimit(response.result)
    return { result, timedOut: timedOut(c), limited }
  }
  const runModel = async (m, idx) => {
    const name = m.driver === 'claudeAgent' ? 'claude' : m.id === PRIMARY.id ? 'codex' : m.id === LAST.id ? 'astra' : (m.key || `model${idx}`)
    if (m.driver === 'codex') return codex(m, name)
    if (m.driver === 'claudeAgent') return opus(m)
    const refused = refuse(m, name)
    if (refused) return refused
    const viaT3 = await runViaT3(m, name)
    if (viaT3) return viaT3
    return { result: null, timedOut: false, limited: false, error: `${m.label} requires T3 Code` }
  }
  const reviewerName = (m, limitedBefore) => {
    if (!limitedBefore.length) {
      if (m.id === PRIMARY.id) return NAMES.codex
      if (m.id === RISKY.id) return NAMES.opus
      return m.driver === 'codex' ? `Codex (${m.id}, ${m.effort})` : `${m.label} (${m.effort})`
    }
    if (!o.opusFirst && m.id === CLAUDE.id && limitedBefore.length === 1 && limitedBefore[0].id === PRIMARY.id) return NAMES.claude
    if (o.opusFirst && m.id === LAST.id && limitedBefore.length === 1 && limitedBefore[0].id === RISKY.id) return NAMES.astra
    if (!o.opusFirst && m.id === LAST.id && limitedBefore.length === 2 && limitedBefore[0].id === PRIMARY.id && limitedBefore[1].id === CLAUDE.id) return NAMES.bothAstra
    const prior = limitedBefore.map((x) => (x.key ? nick(x.key) : x.label)).join(' and ')
    const verb = limitedBefore.length > 1 ? 'were over their usage limits' : 'was over its usage limit'
    return m.driver === 'codex' ? `Codex (${m.id}, ${m.effort}, ${prior} ${verb})` : `${m.label} (${m.effort}; ${prior} ${verb})`
  }
  let activeModel = chain[0], review = null, limitedModels = []
  for (let idx = 0; idx < chain.length; idx++) {
    activeModel = chain[idx]
    review = await runModel(activeModel, idx)
    if (review.result || !review.limited || !treeClean()) break
    if (idx + 1 < chain.length) limitedModels.push(activeModel)
  }
  const executedEntry = review.model && review.model !== activeModel.id ? (t3.findModel(review.model) || { ...activeModel, id: review.model, label: review.model, key: '' }) : activeModel
  const label = reviewerName(executedEntry, limitedModels)
  const r = review.result
  if (!review.unsettled && (!r || !treeClean() || !moveTree(tree, idle))) removeTree()
  if (review.timedOut && (o.approach || t3.isAvailable())) {
    // The caller can report failure while a late launcher still owes us a task id.
    process.exitCode = 3
    const priorLim = limitedModels.length ? `${limitedModels.map((m) => (m.key ? nick(m.key) : m.label)).join(' and ')} ${limitedModels.length > 1 ? 'were over their usage limits' : 'was over its usage limit'}, fallback timed out` : ''
    console.error(o.approach ? `${label} timed out after ${approachTimeout}s: ${dir}` : `no usable review${priorLim ? ` (${priorLim})` : ''}: ${dir}`)
    if (t3.isAvailable()) fs.writeFileSync(at('timed_out'), '3')
    return
  }
  if (!r && review.refused) die(3, `no usable review: ${limitedModels.length ? 'the previous reviewer was over its usage limit and ' : ''}${review.refused}: ${dir}`)
  if (!r && review.limited && allowed.active) {
    const names = [...limitedModels, activeModel].map((m) => (m.key ? nick(m.key) : m.label)).join(' and ')
    die(3, `no usable review: ${names} hit usage limit and no allowed fallback remains: ${dir}`)
  }
  if (!r && review.error) die(3, `no usable review (${review.error}): ${dir}`)
  if (!r) {
    const firstLimited = limitedModels[0] || (review.limited ? activeModel : null)
    const rest = limitedModels.length ? [...limitedModels.slice(1), activeModel].map((m) => m.key || m.label).join(' and ') : ''
    die(3, `no usable review${firstLimited ? ` (${firstLimited.key ? nick(firstLimited.key) : firstLimited.label} was over its usage limit${rest ? `, ${rest} also failed` : ''})` : ''}: ${dir}`)
  }
  if (o.approach) {
    const approach = r.approach.replace(/\r\n?/g, '\n').replace(/^[ \t]*(?:Clean head:|Rounds used:|Follow-ups used:|Resume:|<!-- (?:converge-pr:review|codex-review:history):)/gm, '> $&')
    console.log(JSON.stringify({ head, base, reviewer: label, approach }))
  } else console.log(JSON.stringify({ head, base, since, model: review.model || activeModel.id, evidence: r.evidence, reviewer: label, risky: r.risky, risk: r.risk, design_verdict: r.design_verdict || 'keep', design_reason: r.design_reason || '', counted: r.findings.filter((f) => f.correctness || f.severity !== 'P3').length, findings: r.findings }))
  process.exit(0)
  })().catch((err) => die(3, err?.message || String(err)))
} else {
;(async function collect(until) {
// Detached, so a long review outlives the calling shell's timeout; a finished run with the same key only prints again.
const key = `${request} ${JSON.stringify(REVIEW)} ${head} ${base} ${since} ${JSON.stringify(chain.map((m) => [m.id, m.effort, m.label]))}${o.approach ? ` approach-v4 timeout=${approachTimeout}` : ''}${followUp.merged ? ` ${JSON.stringify(followUp.diffs)}` : ''}${allowed.active ? ` allowed=${allowed.canonical}` : ''}${profile.active ? ` profile=${profile.name}` : ''}`
const alive = () => { try { return process.kill(Number(read(at('pid')) || NaN), 0) } catch (e) { return e.code === 'EPERM' } }
const stillRunning = () => die(75, `still running; run the same command again to keep waiting (log: ${at('log')})`)
// One caller at a time decides whether to start the worker, so two never share its checkout and files. flock, held on
// this process's descriptor after perl exits, is dropped by the kernel when the caller dies, so no lock goes stale.
fs.mkdirSync(dir, { recursive: true })
const lock = acquire(at('lock'))
const same = read(at('key')) === key
const running = () => Boolean(read(at('pid')) && !read(at('exit')) && alive())
if (running()) {
  if (read(at('seen')) || read(at('timed_out')) === '3') {
    const settleUntil = Date.now() + Math.min(30000, Number(o['--wait'] || 540) * 1000)
    while (running() && Date.now() < settleUntil) await sleep(200)
    if (running()) die(2, `previous review in ${dir} is still settling; retry once it exits`)
  } else if (!same) {
    die(2, `another review is running in ${dir}`)
  }
}
if (fs.existsSync(at('unsettled'))) {
  let pendingId = ''
  try { pendingId = JSON.parse(read(at('unsettled'))).taskId || '' } catch {}
  const settled = pendingId && t3.isAvailable() && (() => {
    const st = t3.callToolSync('task_status', { taskId: pendingId }, { timeout: 5000 })
    return Boolean(st.ok && t3.isTaskDone(st.data))
  })()
  if (!settled) die(2, `previous T3 review task ${pendingId || 'unknown'} in ${dir} has unconfirmed cancellation; retry once it settles`)
  fs.rmSync(at('unsettled'), { force: true })
}
let wakePoll
if (!same || read(at('seen')) || (!read(at('exit')) && !alive())) {
  if (running()) die(2, `another review is running in ${dir}`)
  // A retry must not replace the result while an attached caller is still collecting it.
  // The launch lock prevents new readers joining until we have started the next attempt.
  if (read(at('pid'))) {
    const previous = acquire(at('readers'), 'tryExclusive')
    if (previous === null) {
      fs.closeSync(lock)
      // A blocked retry shares one deadline across lock attempts.
      until ??= Date.now() + rawWait * 1000
      const remaining = until - Date.now()
      if (remaining <= 0) stillRunning()
      await sleep(Math.min(100, remaining))
      return collect(until)
    }
    fs.closeSync(previous)
  }
  for (const f of ['exit', 'exit.tmp', 'timed_out', 't3.active', 'seen', 'out']) fs.rmSync(at(f), { force: true })
  fs.writeFileSync(at('key'), key)
  const c = spawn('sh', ['-c', 'd=$1; shift; trap ":" INT TERM; "$@" > "$d/out" 2> "$d/log"; echo $? > "$d/exit.tmp"; mv "$d/exit.tmp" "$d/exit"', 'sh', dir, process.execPath, __filename, base, '--now', head, ...(done.length ? ['--done', done.join('\n')] : []), ...(nonGoals.length ? ['--non-goals', nonGoals.join('\n')] : []), ...(o.approach ? ['--approach', '--approach-timeout', String(approachTimeout)] : o.opusFirst ? ['--opus-first'] : []), ...(profile.active ? ['--profile', profile.name] : []), ...('--models' in o ? ['--models', o['--models']] : []), ...(since ? ['--since', since] : []), ...(promptPriorBlockers.length ? ['--prior-blockers', JSON.stringify(promptPriorBlockers)] : [])], { cwd: root, detached: true, stdio: 'ignore' })
  fs.writeFileSync(at('pid'), String(c.pid))
  // The shell publishes the exit file before exiting. Other callers still find it by polling.
  c.once('exit', () => wakePoll?.())
  c.unref()
}
const worker = Number(read(at('pid')))
const reader = acquire(at('readers'), 'shared')
fs.closeSync(lock)
if (t3.isAvailable() && worker > 1) {
  for (const sig of ['SIGINT', 'SIGTERM']) {
    process.once(sig, () => {
      if (!read(at('exit')) && fs.existsSync(at('t3.active'))) try { process.kill(-worker, sig) } catch {}
      process.exit(sig === 'SIGINT' ? 130 : 143)
    })
  }
}
// Ordinary callers get their full poll window after launch and settlement.
until ??= Date.now() + rawWait * 1000
const pollSteps = [250, 500, 1000, 2000]
for (let poll = 0; !read(at('exit')); poll++) {
  if (poll > 0) {
    const rem = until - Date.now()
    if (rem > 0) await new Promise(resolve => {
      const timer = setTimeout(resolve, Math.min(pollSteps[Math.min(poll - 1, pollSteps.length - 1)], rem))
      wakePoll = () => { clearTimeout(timer); resolve() }
    })
  }
  if (read(at('timed_out')) === '3') {
    fs.writeFileSync(at('seen'), 'yes')
    fs.rmSync(at('timed_out'), { force: true })
    die(3, read(at('log')).trim())
  }
  if (!alive()) {
    if (read(at('exit'))) break
    await sleep(1000) // allow a late exit file before reporting a crash
    if (!alive() && !read(at('exit'))) fs.writeFileSync(at('exit'), '70')
  }
  if (Date.now() > until && !read(at('exit'))) stillRunning()
}
const code = Number(read(at('exit')))
if (code !== 0) { fs.writeFileSync(at('seen'), 'yes'); die(code, `${read(at('out')).slice(-1500)}\n${read(at('log')).slice(-2500)}`) }
const v = JSON.parse(read(at('out')))
fs.closeSync(reader)
if (!o.approach) v.model ??= models.get(v.reviewer)
const out = JSON.stringify(v)
if (o['--pr']) {
  const bodyLock = acquire(path.join(common, 'codex-review-body.lock'))
  let handoff = [v]
  process.once('exit', () => printReview(...handoff))
  const pr = readPrRest(o['--pr'])
  if (pr.headRefOid !== head) die(2, `PR ${o['--pr']} is at ${pr.headRefOid}, not the reviewed ${head}`)
  requirePrBase(pr)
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
    const title = text.match(/^(?:Codex|Claude|Gemini).* reviewed [0-9a-f]{40} .*?\d+ findings, \d+ counted/m)?.[0]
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
  const countLines = (...revs) => run('git', ['diff', '--numstat', '-M', ...revs, '--', '.', ...SKIP.map((p) => `:(exclude,glob)${p}`)], { cwd: root }).split('\n').reduce((t, l) => t + (Number(l.split('\t')[0]) || 0) + (Number(l.split('\t')[1]) || 0), 0)
  const used = Number(old.match(/^Rounds used: (\d+)/m)?.[1] || 0)
  const followUpCounts = Array.from(old.matchAll(/^Follow-ups used:[ \t]*(\d+) of \d+\.?[ \t]*$/gm), m => Number(m[1]))
  const usedFollowUps = followUpCounts.length ? Math.max(...followUpCounts) : 0
  const cleanLineRe = /^Clean head:[ \t]*(none yet|[0-9a-f]{40})(?: from ([0-9a-f]{40}))?[ \t]*$/gm
  const cleanLines = Array.from(old.matchAll(cleanLineRe))
  const activeClean = cleanLines.length === 1 && cleanLines[0][1] !== 'none yet' ? cleanLines[0][1] : ''
  const activeFork = cleanLines.length === 1 ? (cleanLines[0][2] || '') : ''
  const hasUnresolvedFollowUpOnHead = activeClean !== head && new RegExp(`^> Follow-up review — .* reviewed ${head} since `, 'm').test(old)
  const checkUnresolvedFollowUps = () => {
    if (hasUnresolvedFollowUpOnHead) {
      die(2, `this head has an unresolved follow-up review; preserve it until the fix is pushed\n${out}`)
    }
    const unresolved = extractUnresolvedFollowUps(old, activeClean)
    if (unresolved.heads.length) {
      const headTree = git('rev-parse', `${head}^{tree}`)
      for (const badHead of unresolved.heads) {
        if (git('rev-parse', '--verify', `${badHead}^{tree}`) === headTree) {
          die(2, `commit tree is unchanged from unresolved follow-up ${badHead.slice(0, 12)}; fix the reported findings before re-reviewing`)
        }
      }
    }
    return unresolved
  }
  if (since) {
    // Post-clean follow-up path: advance an existing Clean head (own commits and merges of the base, <=200 cumulative lines)
    // when no P0/P1 or correctness blocker remains. Clean follow-ups do not spend the 2-blocker repair budget, so terminal
    // verification of a fix can still advance Clean head even after 2 prior blocker follow-ups.
    if (!old) die(2, 'post-clean --since --pr requires an existing Clean head with a recorded merge base (from <sha>)')
    if (cleanLines.length > 1) die(2, 'ambiguous Clean head lines in the PR review section')
    const blocks = v.design_verdict === 'redesign' || v.findings.some((f) => policy.isBlockingFinding(f))
    const capNotice = '\n> Blocker budget exhausted.'
    const capError = `this PR used all ${FOLLOWUP_MAX_ROUNDS} post-clean follow-up reviews and ${head.slice(0, 12)} still has blocking findings; the owner decides what runs next`
    if (old.includes(followUpBlock + capNotice)) die(2, capError)
    const hasExactReplay = old.includes(followUpBlock)
    if (hasExactReplay && (activeClean === head ? activeFork === mergeBase : blocks)) {
      // Idempotent replay of an already-recorded follow-up review.
    } else {
      const revokeFollowUp = Boolean(activeClean === head && blocks && new RegExp(`^> Follow-up review — .* reviewed ${head} since ${since} `, 'm').test(old))
      if (!revokeFollowUp) {
        if (!activeClean || !activeFork) die(2, 'post-clean --since --pr requires an existing Clean head with a recorded merge base (from <sha>)')
        if (activeClean === head) die(2, `HEAD (${head}) is already the PR's Clean head`)
        if (since !== activeClean) die(2, `--since must match the PR's Clean head (${activeClean}), not ${since}`)
        if (activeFork !== git('merge-base', '--all', base, since)) die(2, `PR merge base changed since Clean head ${since}; a retargeted or rewritten base needs a full review or owner acceptance`)
        const unresolved = checkUnresolvedFollowUps()
        if (!blocks && unresolved.findings.some((f) => !promptPriorBlockers.includes(f))) {
          die(2, 'PR received an unresolved follow-up finding while this review ran; rerun to verify it')
        }
        const countDiffs = (diffs) => diffs.reduce((n, d) => n + countLines(d.from, d.to), 0)
        const deltaN = countDiffs(followUp.diffs)
        if (deltaN > FOLLOWUP_MAX_LINES) {
          die(2, `follow-up delta is ${deltaN} non-test lines (limit ${FOLLOWUP_MAX_LINES}); a larger change needs converge-pr`)
        }
        const originClean = priorFollowUpBlocks
          .map((b) => b.match(/^> Follow-up review — .* reviewed [0-9a-f]{40} since ([0-9a-f]{40}) /)?.[1])
          .find((s) => s && isAncestor(s, since)) || since
        if (originClean !== since) {
          const all = followUpDiffs(originClean)
          if (all.refusal) die(2, all.refusal)
          const cumN = countDiffs(all.diffs)
          if (cumN > FOLLOWUP_MAX_LINES) {
            die(2, `cumulative follow-up delta from ${originClean.slice(0, 12)} is ${cumN} non-test lines (limit ${FOLLOWUP_MAX_LINES}); a larger change needs a full review`)
          }
        }
      }
      const approved = !revokeFollowUp && !blocks
      const capped = !revokeFollowUp && blocks && usedFollowUps >= FOLLOWUP_MAX_ROUNDS
      const nextFollowUps = revokeFollowUp ? Math.max(usedFollowUps, 1) : blocks && !capped ? usedFollowUps + 1 : usedFollowUps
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
      const section = `${inner}\n${followUpBlock}${capped ? capNotice : ''}\n${END}`
      const next = [...body.slice(0, s), section, ...body.slice(end + 1)].join('\n')
      fs.writeFileSync(at('body.md'), next)
      writePrBodyRest(o['--pr'], at('body.md'))
      const current = readPrRest(o['--pr'])
      if (current.headRefOid !== head || current.baseRefOid !== pr.baseRefOid) die(2, 'PR moved while recording the review')
      if (capped) die(2, capError)
    }
    fs.closeSync(bodyLock)
  } else {
  // The small path is one review and one re-review of a fixed head; the count stops converge-pr from starting over.
  // Only this script's line names a full reviewed SHA and base; printing the first review again does not count twice.
  const prev = old.match(/^(?!> ).* reviewed ([0-9a-f]{40})(?: since [0-9a-f]{40})? against [0-9a-f]{40}: \d+ findings/m)?.[1]
  checkUnresolvedFollowUps()
  if (!used && /^- (?:\[P[0-3]\] \[correctness\] |\S+ P[0-3] .+: \[correctness\] )/m.test(old)) die(2, 'an earlier correctness finding needs converge-pr on this PR')
  if (used && !prev) die(2, 'this PR already has a workflow review; run converge-pr for another round')
  const again = !o.last && used === 1 && prev === head
  const prior = old.match(/^Clean head: (none yet|[0-9a-f]{40})(?: from ([0-9a-f]{40}))?$/m)
  const cleanBefore = prior?.[1] === head
  const changedDiff = prev === head && !since && prior?.[2] && prior[2] !== mergeBase
  const revoke = used >= 2 && prev === head && (cleanBefore || changedDiff)
  if ((used >= 2 && !revoke) || (o.last && !revoke && (used !== 1 || !prev || prev === head))) die(2, used >= 2 ? 'this PR used both small-change reviews; hand back to the owner' : '--last re-reviews a fixed head once, after this script\'s first review')
  const n = countLines(`${base}...${head}`)
  const needsClosure = v.findings.some((f) => f.correctness && policy.isBlockingFinding(f))
  const small = n <= SMALL_LINES && !v.risky && !needsClosure && v.design_verdict !== 'redesign'
  // Only policy-blocking P0/P1 findings keep the head unclean; P2/P3 and demoted risks remain advisory.
  const blocks = v.findings.some((f) => policy.isBlockingFinding(f))
  if (revoke && !(blocks || !small || changedDiff)) die(2, 'this PR used both small-change reviews; hand back to the owner')
  // A PR that leaves the small path keeps its count, so converge-pr continues from it instead of starting over.
  const why = v.design_verdict === 'redesign' ? `design_verdict=redesign (${String(v.design_reason || '').replace(/\s+/g, ' ').trim()})` : v.risky ? String(v.risk || '').replace(/\s+/g, ' ').trim() : needsClosure ? 'correctness needs independent verification' : ''
  const size = [!small && `Not small (${n} non-test lines${why ? `; ${why}` : ''}): it needs converge-pr.`, (small || used) && `Rounds used: ${again || revoke ? used : used + 1} of 2.`, usedFollowUps && `Follow-ups used: ${usedFollowUps} of ${FOLLOWUP_MAX_ROUNDS}.`].filter(Boolean)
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
    writePrBodyRest(o['--pr'], at('body.md'))
  }
  // A second body write could erase a concurrent edit. The checker validates the recorded merge base.
  const current = readPrRest(o['--pr'])
  if (current.headRefOid !== head || current.baseRefOid !== pr.baseRefOid) die(2, 'PR moved while recording the review')
  fs.closeSync(bodyLock)
  }
} else if (since) printReview(v)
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
