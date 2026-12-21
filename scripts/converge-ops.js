// Private commands shared by the native workflow and the Codex launcher.
const fs = require('node:fs')
const { execFileSync, spawnSync } = require('node:child_process')
const { createHash, randomUUID } = require('node:crypto')
const { join } = require('node:path')

const [op, pr, head, target, base, editAt, changed, pageSize] = process.argv.slice(2)
const git = (...args) => execFileSync('git', args, { encoding: 'utf8' }).trim()
const dir = git('rev-parse', '--absolute-git-dir')
const file = join(dir, 'converge-bot-threads.json')
const ids = join(dir, 'converge-rr-ids.json')
const run = (args) => execFileSync('gh', args, { encoding: 'utf8', stdio: 'pipe', maxBuffer: 64 * 1024 * 1024 })
const print = value => console.log(JSON.stringify(value))
const short = (s, n) => Array.from((s || '').replace(/[\r\n]+/g, ' ')).slice(0, n).join('')

function failure(exitCode, logPath) {
  const fd = fs.openSync(logPath, 'r')
  const tail = Buffer.alloc(1200)
  const n = fs.readSync(fd, tail, 0, tail.length, Math.max(0, fs.fstatSync(fd).size - tail.length))
  fs.closeSync(fd)
  print({ exitCode, logPath, diagnostic: tail.toString('utf8', 0, n).replace(/[\x00-\x1f]+/g, ' ') })
  // The workflow reserves shell exit 75 for a reviewer still running.
  process.exitCode = exitCode === 75 ? 1 : exitCode
}

function gate(command) {
  const log = join(dir, `converge-gate-${randomUUID()}.log`)
  const fd = fs.openSync(log, 'wx', 0o600)
  const result = spawnSync('bash', ['-eo', 'pipefail', '-c', command], { stdio: ['ignore', fd, fd] })
  fs.closeSync(fd)
  if (result.error) throw result.error
  if (result.status !== 0) failure(result.status ?? 1, log)
  else fs.rmSync(log, { force: true })
}

const bots = new Set(['coderabbitai', 'cursor'])
const fields = `nodes {
  __typename
  ... on CheckRun { id name status conclusion title startedAt completedAt isRequired(pullRequestId:$id) checkSuite { app { slug } } }
  ... on StatusContext { id context state description createdAt isRequired(pullRequestId:$id) creator { login } }
}`
const query = `query($id:ID!, $endCursor:String) {
  node(id:$id) { ... on PullRequest {
    headRefOid baseRefName baseRefOid
    commits(last:${op === 'bots' ? 20 : 1}) { nodes { commit { oid statusCheckRollup {
      contexts(first:100${op === 'bots' ? '' : ', after:$endCursor'}) {
        pageInfo { hasNextPage ${op === 'bots' ? '' : 'endCursor'} } ${fields}
      }
    } } } }
    ${op === 'bots' ? `reviewThreads(first:100, after:$endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes { id isResolved path line comments(first:1) { nodes { author { __typename login } body } } }
    }` : ''}
  } }
}`

/** REST path of the PR, so plain reads spend the REST quota instead of the shared GraphQL one. */
function prPath() {
  const url = String(pr).match(/^https:\/\/[^/]+\/([^/]+)\/([^/]+)\/pull\/(\d+)/)
  if (url) return `repos/${url[1]}/${url[2]}/pulls/${url[3]}`
  if (/^\d+$/.test(String(pr))) return `repos/{owner}/{repo}/pulls/${pr}`
  throw new Error(`invalid PR identifier: ${pr}`)
}

let prNodeId
function snapshot() {
  prNodeId ??= run(['api', prPath(), '--jq', '.node_id']).trim()
  const id = prNodeId
  const pages = JSON.parse(run(['api', 'graphql', '--paginate', '--slurp', '-f', `query=${query}`, '-f', `id=${id}`]))
  if (!pages.length) throw new Error('empty PR response')
  const nodes = pages.map(p => p.data.node)
  if (nodes.some(n => (n.baseRefName && n.baseRefName !== target) || (n.baseRefOid && n.baseRefOid !== base))) return null
  if (nodes.some(n => n.headRefOid !== head)) {
    if (op === 'record') return null
    throw new Error('PR has not reached the reviewed head')
  }
  const contexts = nodes.map(n => {
    const commit = n.commits.nodes.find(c => c.commit.oid === head)?.commit
    if (!commit) throw new Error('expected commit missing from PR')
    return commit.statusCheckRollup?.contexts
  })
  // Thread pages repeat the first page of checks. CI pages instead continue the checks cursor.
  const checks = op === 'bots' ? contexts[0]?.nodes ?? [] : contexts.flatMap(c => c?.nodes ?? [])
  return { nodes, checks, truncated: op === 'bots' && !!contexts[0]?.pageInfo?.hasNextPage }
}

const name = c => c.context ?? c.name ?? ''
const app = c => c.checkSuite?.app?.slug ?? c.creator?.login ?? ''
const pending = c => ['PENDING', 'EXPECTED'].includes(c.state) || (c.status && c.status !== 'COMPLETED')
const failed = c => ['FAILURE', 'ERROR', 'TIMED_OUT', 'ACTION_REQUIRED', 'CANCELLED', 'STARTUP_FAILURE'].includes(c.conclusion ?? c.state)
const record = c => c.__typename === 'CheckRun' && /(^|\/)\s*Review record$/i.test(name(c))
const started = c => c.startedAt || c.createdAt || ''
const latest = checks => checks.sort((a, b) => (started(a) || a.completedAt || '').localeCompare(started(b) || b.completedAt || '')).at(-1)

function groups(checks) {
  const byCheck = new Map()
  for (const c of checks) {
    const key = JSON.stringify([c.__typename, app(c), name(c)])
    if (!byCheck.has(key)) byCheck.set(key, [])
    byCheck.get(key).push(c)
  }
  return [...byCheck.values()]
}

function summary({ nodes, checks, truncated }) {
  const required = groups(checks.filter(c => c.isRequired && !record(c))).map(latest)
  function names(matches) {
    const all = [...new Set(required.filter(matches).map(name))].sort()
    const first = all.slice(0, 8).map(s => short(s, 50))
    if (all.length > 8) first.push(`and ${all.length - 8} more`)
    return first
  }
  const hasRR = nodes[0].commits.nodes.some(({ commit }) => commit.statusCheckRollup?.contexts?.nodes.some(record))
  return { head, hasRR: hasRR || checks.some(record), truncated, failedReq: names(failed), pendingReq: names(pending) }
}

function reviewStatus(checks, before) {
  const states = groups(checks.filter(record)).map(group => {
    const fresh = group.filter(c => !before.has(c.id) && (started(c) >= editAt || (!started(c) && pending(c))))
    if (!fresh.length || fresh.some(pending)) return 'PENDING'
    const last = latest(fresh)
    return failed(last) ? 'FAIL' : last.conclusion === 'SUCCESS' ? 'PASS' : 'PENDING'
  })
  if (!states.length || states.includes('PENDING')) return 'PENDING'
  return states.includes('FAIL') ? 'FAIL' : 'PASS'
}

function silentBots(node) {
  const notes = new Map()
  for (const { commit } of node.commits.nodes) {
    for (const c of commit.statusCheckRollup?.contexts?.nodes ?? []) {
      if (!bots.has(app(c))) continue
      const label = short(name(c), 30)
      if (!notes.has(label)) notes.set(label, 'no result on the head yet')
      if (commit.oid !== head) continue
      const note = short(c.description ?? c.title, 60)
      notes.set(label, pending(c) ? 'still pending' : c.conclusion === 'SKIPPED' ? 'skipped' : /rate.?limit|skipped/i.test(note) ? note : '')
    }
  }
  return [...notes].filter(([, note]) => note).slice(0, 6).map(([label, note]) => `${label}: ${note}`)
}

function readBots(nodes) {
  const threads = []
  for (const t of nodes.flatMap(n => n.reviewThreads.nodes)) {
    const comment = t.comments.nodes[0]
    if (t.isResolved || comment?.author?.__typename !== 'Bot' || !bots.has(comment.author.login)) continue
    const body = comment.body
    const lines = body.replace(/<!--.*?-->|<[^>]*>/gs, '').split('\n')
    const top = lines.find(l => /\S/.test(l)) || ''
    const marker = top.match(/(?:\*\*|_)\s*(?:[^\w*_\s]+\s+)?(Critical|Major|Nitpick|Trivial)\s*(?:\*\*|_)/)?.[1]
    const high = /^\s*\*\*(?:Critical|High) Severity\*\*\s*$/m.test(body.replace(/<!--|-->/g, ''))
    const severity = high || ['Critical', 'Major'].includes(marker) ? 'P1' : marker ? 'P3' : 'P2'
    const title = (lines.find(l => /^\s*(\*\*[^*]+\*\*|#+ .+)\s*$/.test(l)) ?? lines[0]).replace(/[*#]/g, '').replace(/^ /, '')
    const hash = createHash('sha256').update(JSON.stringify([t.id, t.path, severity, title, body])).digest('hex').slice(0, 12)
    threads.push({ id: `B${threads.length + 1}`, thread: t.id, file: t.path, line: t.line || 0, severity, title, scenario: body, hash })
  }
  // Older snapshots may be readable by other users. Never reuse their inode.
  const temp = `${file}.${randomUUID()}`
  fs.writeFileSync(temp, JSON.stringify(threads), { flag: 'wx', mode: 0o600 })
  fs.renameSync(temp, file)
  for (const { scenario, title, ...t } of threads.slice(0, Number(pageSize))) print({ ...t, title: short(title, 80) })
  const content = JSON.stringify(threads.map(({ line, ...t }) => t)) + '\n'
  const threadHash = execFileSync('git', ['hash-object', '--stdin'], { input: content, encoding: 'utf8' }).trim()
  return { file, count: threads.length, threadHash, silent: silentBots(nodes[0]) }
}

const etags = new Map()
/** True when GitHub answers 304 to a conditional REST read of a single-page response, which costs no rate limit. */
function unchanged(path) {
  const prev = etags.get(path)
  const r = spawnSync('gh', ['api', '-i', ...(prev ? ['-H', `If-None-Match: ${prev.tag}`] : []), path], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 })
  const headers = (r.stdout || '').split(/\r?\n\r?\n/, 1)[0]
  const status = headers.match(/^HTTP\/\S+\s+(\d+)/m)?.[1]
  if (status === '304') return Boolean(prev && !prev.paginated)
  const tag = headers.match(/^etag:\s*(.+?)\s*$/im)?.[1]
  const paginated = /^link:.*\brel="next"/im.test(headers)
  if (status === '200' && tag) etags.set(path, { tag, paginated })
  else etags.delete(path)
  return false
}

/** PR state, checks and statuses of the reviewed head have not changed since the last poll. */
function quiet() {
  const path = prPath()
  const repo = path.replace(/\/pulls\/\d+$/, '')
  return [path, `${repo}/commits/${head}/check-runs?per_page=100`, `${repo}/commits/${head}/status`].map(unchanged).every(Boolean)
}

function readIds() {
  try {
    const raw = fs.readFileSync(ids, 'utf8').trim()
    const parsed = raw ? JSON.parse(raw) : []
    return Array.isArray(parsed) ? parsed : []
  } catch (e) {
    if (e.code === 'ENOENT') return []
    throw e
  }
}

function checks() {
  const wait = op === 'record'
  const before = new Set(wait && changed === '1' ? readIds() : [])
  const attempts = wait ? 10 : 3
  let last
  if (wait) quiet()
  for (let i = 0; i < attempts; i++) {
    if (i) execFileSync('sleep', [String(wait ? (i === 1 ? 2 : i === 2 ? 3 : 5) : i * 2)])
    if (wait && last && i + 1 < attempts && quiet()) continue
    let data
    try { data = snapshot() } catch (e) {
      last = null
      if (i + 1 < attempts) continue
      const log = join(dir, `converge-${op}-${randomUUID()}.log`)
      fs.writeFileSync(log, e.stderr || (e.status ? 'GitHub read failed' : e.message), { flag: 'wx', mode: 0o600 })
      return failure(e.status || 1, log)
    }
    if (!data) return print({ status: 'MOVED' })
    const ci = summary(data)
    if (!wait) {
      fs.writeFileSync(ids, JSON.stringify(data.checks.filter(record).map(c => c.id).filter(Boolean)))
      return print(op === 'bots' ? { ...ci, ...readBots(data.nodes) } : ci)
    }
    last = data
    const status = ci.failedReq.length ? 'REQ_FAIL' : reviewStatus(data.checks, before)
    if (status !== 'PENDING' || i + 1 === attempts) return print({ ...ci, status })
  }
}

if (op === 'gate') gate(pr)
else checks()
