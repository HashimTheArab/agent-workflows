// Private commands shared by the native workflow and the Codex launcher.
const fs = require('node:fs')
const { execFileSync, spawn, spawnSync } = require('node:child_process')
const { createHash, randomUUID } = require('node:crypto')
const { basename, join } = require('node:path')

const [op, pr, head, target, , editAt, changed, pageSize] = process.argv.slice(2)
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

// Runs the fixer's test command once on the candidate and once on the prior code with only the candidate's checks added.
// It records what happened and judges nothing. A queue can outlast the caller's shell limit, so a detached worker does it.
const PROOF = 'converge-proof-', PROOF_LIMIT = 90 * 60000, PROOF_TREE = join(dir, 'converge-prooftree')
const readJson = (f) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')) } catch { return null } }
const workerPid = (home) => readJson(join(home, 'pid'))
// Everything a proof starts inherits a variable named after it, even a process that detaches or outlives its parent. A saved process number
// alone may by now belong to another program. Without /proc, ps shows the environment, except that of macOS's own bash: run.sh is known by its exact command.
const markOf = (home) => basename(home).replace(/-/g, '_').toUpperCase()
const processes = () => {
  if (!fs.existsSync('/proc/self/environ')) {
    return spawnSync('ps', ['-A', '-Eww', '-o', 'pgid=,args='], { encoding: 'utf8', maxBuffer: 1 << 28 }).stdout.split('\n')
      .map((line) => line.trim().match(/^(\d+) +(.*)$/)).filter(Boolean).map(([, group, text]) => ({ group: Number(group), text, env: text.split(' ') }))
  }
  return fs.readdirSync('/proc').filter((pid) => /^\d+$/.test(pid)).flatMap((pid) => {
    const read = (name) => fs.readFileSync(`/proc/${pid}/${name}`, 'latin1')
    try { return { group: Number(read('stat').replace(/.*\) /s, '').split(' ')[2]), env: read('environ').split('\0') } } catch { return [] }
  })
}
const groupsOf = (home) => [...new Set(processes()
  .filter(({ group, text, env }) => group > 1 && (env.includes(`${markOf(home)}=1`) || text === `bash .converge-proof/run.sh ${basename(home)}`)).map(({ group }) => group))]
const signalGroup = (group, signal) => { try { return process.kill(-group, signal) } catch { return false } }
const working = (home) => {
  const pid = workerPid(home)
  if (!pid) return Date.now() - fs.statSync(home).mtimeMs < 10000
  // The worker limits the job itself; this ends one stuck before or after it, such as in a Git hook.
  if (Date.now() - fs.statSync(join(home, 'pid')).mtimeMs > PROOF_LIMIT + 5 * 60000) return false
  try { return process.kill(pid, 0) && groupsOf(home).includes(pid) } catch { return false }
}
const dropTree = () => {
  spawnSync('git', ['worktree', 'remove', '--force', '--force', PROOF_TREE], { stdio: 'ignore' })
  fs.rmSync(PROOF_TREE, { recursive: true, force: true })
}
// The groups are listed before the first signal: they outlive their leaders while a test still runs.
async function stopWorker(home) {
  let left = groupsOf(home)
  for (const signal of ['SIGTERM', 'SIGKILL']) {
    left = left.filter((group) => signalGroup(group, signal))
    for (let i = 0; left.length && i < 20; i++) {
      await new Promise((r) => setTimeout(r, 100))
      left = left.filter((group) => signalGroup(group, 0))
    }
  }
  dropTree()
}

async function prove(spec) {
  const home = join(dir, PROOF + createHash('sha256').update(dir + spec).digest('hex').slice(0, 16)), done = join(home, 'result.json')
  let mine = true
  try { fs.mkdirSync(home, { mode: 0o700 }) } catch (e) { if (e.code !== 'EEXIST') throw e; mine = false }
  if (mine) {
    for (const old of fs.readdirSync(dir).filter((n) => n.startsWith(PROOF)).map((n) => join(dir, n)).filter((d) => d !== home)) {
      // One review runs per worktree, so an unfinished proof of other commits or tests is left over from a stopped run.
      if (!fs.existsSync(join(old, 'result.json'))) await stopWorker(old)
      fs.rmSync(old, { recursive: true, force: true })
    }
    const worker = spawn(process.execPath, [__filename, 'prove-worker', spec, home], { detached: true, stdio: 'ignore', env: { ...process.env, [markOf(home)]: '1' } })
    fs.writeFileSync(join(home, 'pid'), String(worker.pid))
    worker.unref()
  }
  // Waiting on a timer lets Node reap a worker that died, which would otherwise still look alive.
  for (const end = Date.now() + 540000; Date.now() < end; await new Promise((r) => setTimeout(r, 500))) {
    const alive = working(home)
    let result = readJson(done)
    if (result) return print(result)
    if (!alive) {
      await stopWorker(home)
      result = { skipped: 'the proof worker stopped before it finished' }
      fs.writeFileSync(done, JSON.stringify(result))
      return print(result)
    }
  }
  process.exitCode = 75
}

async function proveWorker(spec, home) {
  const { before, head, command, paths, runner } = JSON.parse(spec)
  const at = (name) => join(home, name), tree = PROOF_TREE, log = at('log'), mark = `proof-${randomUUID()}`, runMark = mark.replace(/-/g, '_').toUpperCase()
  let result
  try {
    const raw = execFileSync('git', ['diff', '--raw', '-z', '--no-renames', '--no-abbrev', '--ignore-submodules=none', before, head], { encoding: 'utf8', maxBuffer: 1 << 28 }).split('\0')
    const changed = new Map()
    for (let i = 0; i + 1 < raw.length; i += 2) {
      const [oldMode, mode, , blob] = raw[i].slice(1).split(' ')
      if ([oldMode, mode].some((m) => m === '120000' || m === '160000')) throw new Error('the fix changes a symlink or submodule')
      changed.set(raw[i + 1], { mode, blob })
    }
    const missing = paths.find((p) => !Number(changed.get(p)?.mode))
    if (missing) throw new Error(`${missing} is not a file the fix added or changed`)
    const index = { encoding: 'utf8', env: { ...process.env, GIT_INDEX_FILE: at('index') } }
    execFileSync('git', ['read-tree', before], index)
    for (const p of paths) execFileSync('git', ['update-index', '--add', '--replace', '--cacheinfo', `${changed.get(p).mode},${changed.get(p).blob},${p}`], index)
    const prior = execFileSync('git', ['write-tree'], index).trim()
    if (prior === git('rev-parse', `${head}^{tree}`)) throw new Error('the fix changes nothing besides its checks')

    dropTree()
    git('worktree', 'add', '-q', '--detach', '--force', tree, head)
    const files = join(tree, '.converge-proof')
    fs.mkdirSync(files)
    git('diff', '--binary', '--full-index', '--no-renames', '--no-ext-diff', '--no-textconv', '--no-color', '--src-prefix=a/', '--dst-prefix=b/', `--output=${join(files, 'prior.patch')}`, head, prior)
    fs.writeFileSync(join(files, 'command.sh'), command)
    fs.writeFileSync(join(files, 'mark'), `${runMark}=1`)
    // Both runs use one folder, since build caches key on its path, and each starts without ignored files such as a test database.
    fs.writeFileSync(join(files, 'run.sh'), `stop() {
  kill -KILL -- -$tests 2> /dev/null
  if [ -e /proc/self/environ ]; then grep -lszxF -f .converge-proof/mark /proc/[0-9]*/environ | cut -d / -f 3
  else ps -A -Eww -o pid=,args= | grep -F -f .converge-proof/mark; fi | while read -r pid _; do kill -KILL $pid 2> /dev/null; done
}
run() {
  git -c core.hooksPath=/dev/null checkout -q --force --detach ${head} && git clean -ffdxq -e /.converge-proof || exit 1
  if [ "$1" = prior ]; then git apply --whitespace=nowarn .converge-proof/prior.patch || exit 1; fi
  printf '\\n%s %s start\\n' ${mark} "$1"
  { env ${runMark}=1 bash -eo pipefail .converge-proof/command.sh; exit $?; } < /dev/null &
  tests=$!
  wait $tests
  code=$?
  stop
  printf '\\n%s %s exit %s\\n' ${mark} "$1" "$code"
}
# Each run's tests are stopped with all they started, so a server from the first run can't answer the second. The mark also finds detached ones.
set -m
trap 'stop; exit 143' TERM
run candidate
run prior
`)
    const fd = fs.openSync(log, 'wx', 0o600)
    const job = spawn('bash', ['-c', `${runner} bash .converge-proof/run.sh ${basename(home)}`], { cwd: tree, stdio: ['ignore', fd, fd] })
    fs.closeSync(fd)
    const timers = [
      setTimeout(() => { process.on('SIGTERM', () => {}); process.kill(-process.pid, 'SIGTERM') }, PROOF_LIMIT),
      setTimeout(() => job.kill('SIGKILL'), PROOF_LIMIT + 10000),
    ]
    const status = await new Promise((resolve, reject) => job.once('error', reject).once('exit', (code, signal) => resolve(signal || `exit ${code}`)))
    timers.forEach(clearTimeout)
    const out = fs.readFileSync(log, 'latin1')
    const exit = (name) => out.match(new RegExp(`^${mark} ${name} exit (\\d+)\\s*$`, 'm'))?.[1]
    if (!exit('candidate') || !exit('prior')) throw new Error(`the job did not finish both runs (${status})`)
    result = { candidate: Number(exit('candidate')), prior: Number(exit('prior')), mark, log }
  } catch (e) {
    result = { skipped: short(e.message, 200), ...(fs.existsSync(log) ? { log } : {}) }
  }
  // run.sh ends its own tests, unless it was killed or suspended itself.
  groupsOf(home).filter((group) => group !== process.pid).forEach((group) => signalGroup(group, 'SIGKILL'))
  dropTree()
  fs.writeFileSync(at('result.tmp'), JSON.stringify(result))
  fs.renameSync(at('result.tmp'), at('result.json'))
  // Ends whatever the tests left running in this worker's group, and the worker with it.
  process.kill(-process.pid, 'SIGKILL')
}

const bots = new Set(['coderabbitai', 'cursor'])
const fields = `nodes {
  __typename
  ... on CheckRun { id name status conclusion title startedAt completedAt isRequired(pullRequestId:$id) checkSuite { app { slug } } }
  ... on StatusContext { id context state description createdAt isRequired(pullRequestId:$id) creator { login } }
}`
const query = `query($id:ID!, $endCursor:String) {
  node(id:$id) { ... on PullRequest {
    headRefOid baseRefName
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
  if (nodes.some(n => n.baseRefName && n.baseRefName !== target)) return null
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
else if (op === 'prove') prove(pr)
else if (op === 'prove-worker') proveWorker(pr, head)
else checks()
