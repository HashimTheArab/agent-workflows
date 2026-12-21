#!/usr/bin/env node
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')
const { once } = require('node:events')
const t3 = require(path.join(__dirname, 't3-delegate.js'))

// Codex cannot run Claude: the workflow's judge steps go to the first Codex model on the review fallback chain.
const judge = [t3.ROLES.judge, ...t3.ROLES.reviewFallback].map((k) => t3.MODELS[k]).find((m) => m.driver === 'codex')
// Keyed by the Claude aliases the workflow passes to agent().
const models = { [t3.model('judge').claudeAlias]: judge, [t3.model('shell').claudeAlias]: t3.model('execute') }
const workflow = path.join(__dirname, '../plugins/engineering-workflows/workflows/converge-pr.js')
const LIMIT = /usage limit|rate.?limit|too many requests|\b429\b|hit your .*limit/i

function strictSchema(key, value) {
  if (value?.type !== 'object') return value
  return { ...value, additionalProperties: false, required: Object.keys(value.properties) }
}

const activeCleanups = new Set()
for (const sig of ['SIGINT', 'SIGTERM']) {
  process.once(sig, async () => {
    await Promise.allSettled([...activeCleanups].map(cleanup => cleanup(sig)))
    process.exit(sig === 'SIGINT' ? 130 : 143)
  })
}

async function runShell(label, cmd) {
  console.error(`${label} (bash)`)
  for (;;) {
    const child = spawn('bash', ['-c', cmd], { stdio: ['ignore', 'pipe', 'pipe'], detached: true })
    let out = '', timedOut = false, killTimer = null
    const killGroup = (sig) => { if (child.pid) try { process.kill(-child.pid, sig) } catch {} }
    activeCleanups.add(killGroup)
    const timer = setTimeout(() => {
      timedOut = true
      killGroup('SIGTERM')
      killTimer = setTimeout(() => killGroup('SIGKILL'), 2000)
      killTimer.unref()
    }, 600000)
    timer.unref()
    const append = (chunk) => {
      out += chunk
      if (out.length > 65536) out = out.slice(-16384)
    }
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', append)
    child.stderr.on('data', append)
    let code, signal
    try {
      ;[code, signal] = await once(child, 'close')
    } finally {
      activeCleanups.delete(killGroup)
      clearTimeout(timer)
      if (killTimer) clearTimeout(killTimer)
      if (timedOut) killGroup('SIGKILL')
    }
    if (code === 75 && !timedOut) continue
    return { exitCode: timedOut ? 124 : (code ?? (signal ? 128 : 1)), output: out.slice(-6000) }
  }
}

async function main() {
  const args = JSON.parse(fs.readFileSync(0, 'utf8'))
  const source = fs.readFileSync(workflow, 'utf8').replace(/^export const meta =/, 'const meta =')
  const AsyncFunction = (async () => {}).constructor
  const run = new AsyncFunction('args', 'agent', 'parallel', 'phase', 'log', 'codexHost', source)
  const parallel = async (steps) => {
    const settled = await Promise.allSettled(steps.map((step) => Promise.resolve().then(step)))
    return settled.map((r) => (r.status === 'fulfilled' ? r.value : null))
  }
  let t3Caps = null
  if (t3.isAvailable()) {
    const res = await t3.callToolAsync('orchestrator_capabilities', {})
    if (res.ok) t3Caps = res.data
  }
  const resolveT3Target = (model) => t3.resolveTarget(t3Caps, { driverKinds: ['codex'], model: models[model].id, effort: models[model].effort })
  const host = { scripts: __dirname, primary: t3.model('reviewPrimary').id, deep: judge.id, risky: t3.model('reviewRisky').label, resolveT3Target, sh: runShell }
  const wtState = () => {
    if (!args.wt) return ''
    const h = spawnSync('git', ['-C', args.wt, 'rev-parse', 'HEAD'], { encoding: 'utf8' })
    const s = spawnSync('git', ['-C', args.wt, 'status', '--porcelain'], { encoding: 'utf8' })
    return h.status === 0 && s.status === 0 ? `${h.stdout.trim()}\n${s.stdout}` : null
  }
  const gitDir = (() => {
    if (!args.wt) return ''
    const g = spawnSync('git', ['-C', args.wt, 'rev-parse', '--absolute-git-dir'], { encoding: 'utf8' })
    return g.status === 0 ? g.stdout.trim() : ''
  })()
  const unsettledFile = gitDir ? path.join(gitDir, 'converge-unsettled.json') : ''
  const readUnsettled = () => {
    if (!unsettledFile || !fs.existsSync(unsettledFile)) return []
    try {
      const parsed = JSON.parse(fs.readFileSync(unsettledFile, 'utf8'))
      if (Array.isArray(parsed?.tasks)) return parsed.tasks
      if (parsed && typeof parsed === 'object' && 'taskId' in parsed) return [{ key: '', taskId: parsed.taskId || '' }]
    } catch {}
    return [{ key: '', taskId: '' }]
  }
  const writeUnsettled = (tasks) => {
    if (!unsettledFile) return
    if (!tasks.length) { fs.rmSync(unsettledFile, { force: true }); return }
    const tmp = `${unsettledFile}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}.tmp`
    fs.writeFileSync(tmp, JSON.stringify({ tasks }))
    fs.renameSync(tmp, unsettledFile)
  }
  const recordUnsettled = (taskId = '', key = '') => {
    if (!unsettledFile) return
    const tasks = readUnsettled().filter((t) => !(key && t.key === key) && !(taskId && t.taskId === taskId))
    tasks.push({ key, taskId })
    writeUnsettled(tasks)
  }
  const clearUnsettledKey = (key) => {
    if (!unsettledFile || !key || !fs.existsSync(unsettledFile)) return
    writeUnsettled(readUnsettled().filter((t) => t.key !== key))
  }
  const checkUnsettled = () => {
    if (!unsettledFile || !fs.existsSync(unsettledFile)) return
    const settledIds = new Set()
    for (const entry of readUnsettled()) {
      const pendingId = entry?.taskId || ''
      if (!pendingId || settledIds.has(pendingId) || !t3.isAvailable()) continue
      const st = t3.callToolSync('task_status', { taskId: pendingId }, { timeout: 5000 })
      if (st.ok && t3.isTaskDone(st.data)) settledIds.add(pendingId)
    }
    const remaining = readUnsettled().filter((entry) => !entry?.taskId || !settledIds.has(entry.taskId))
    if (settledIds.size) writeUnsettled(remaining)
    if (remaining.length) {
      const ids = remaining.map((t) => t?.taskId || 'unknown').join(', ')
      throw Object.assign(new Error(`previous T3 task(s) ${ids} in ${args.wt} have unconfirmed cancellation; retry once settled`), { settled: false })
    }
  }
  checkUnsettled()
  const agent = async (prompt, { label, model, schema }) => {
    if (!Object.hasOwn(models, model)) throw new Error(`Unknown model for ${label}: ${model}`)
    const { id, effort } = models[model]
    const readOnly = Boolean(schema.properties.findings || schema.properties.verdict)
    // workspace-write protects .git, blocking git commit (fixer) and git worktree add (closure).
    const sandboxArgs = readOnly ? ['--sandbox', 'read-only'] : ['--sandbox', 'danger-full-access']
    const t3Target = resolveT3Target(model)
    const initial = wtState()
    for (let attempt = 0; attempt < 2; attempt++) {
      if (attempt > 0 && (initial === null || wtState() !== initial)) {
        console.error(`${label}: worktree changed before rate-limit retry; aborting retry`)
        throw new Error(`${label} returned no usable result\nworktree changed before rate-limit retry`)
      }
      if (t3Target) {
        checkUnsettled()
        let retryTimer = null, signaled = false, errTail = '', lateSettled = false
        const pendingKey = `${label}:${Date.now()}:${Math.random().toString(16).slice(2)}`
        const sigCleanup = () => { signaled = true; if (retryTimer) clearTimeout(retryTimer) }
        activeCleanups.add(sigCleanup)
        try {
          console.error(`${label} (t3:${t3Target.providerInstanceId}/${t3Target.model}, ${effort})${attempt ? ' [retry]' : ''}`)
          const res = await t3.runTaskAsync({
            target: t3Target,
            prompt: `You are one step inside converge-pr. Use 0 for an unknown line and "" for inapplicable text fields.\n${prompt}`,
            schema,
            role: readOnly ? 'review' : 'implementation',
            title: `converge-pr: ${label}`,
            cwd: args.wt,
            readOnly,
            timeoutMs: 3 * 3600000,
            onCancelRegister: (cancel) => {
              const fn = (sig) => { signaled = true; return cancel(`interrupted by ${sig}`) }
              activeCleanups.add(fn)
              return () => activeCleanups.delete(fn)
            },
            onLateCancel: ({ settled, taskId }) => {
              if (settled) {
                lateSettled = true
                clearUnsettledKey(pendingKey)
              } else {
                recordUnsettled(taskId || '', pendingKey)
              }
            },
          })
          if (res.settled === false && !lateSettled) recordUnsettled(res.taskId || '', pendingKey)
          if (readOnly && (initial === null || wtState() !== initial)) throw new Error('worktree changed during read-only task')
          if (res.ok) return res.result
          errTail = res.text || res.error || ''
          throw Object.assign(new Error(`${label} failed (${res.status}: ${res.error})`), { settled: res.settled !== false })
        } catch (error) {
          const untouched = initial !== null && wtState() === initial
          if (attempt === 0 && !signaled && error.settled !== false && untouched && LIMIT.test(errTail)) {
            const m = errTail.match(/(?:retry[- ]after|try again in)\D{0,10}(\d+)\s*(?:s|sec|second)/i)
            const delayMs = Math.min(30, Math.max(1, Number(m?.[1] || 2))) * 1000
            console.error(`${label} hit rate limit; retrying once in ${delayMs / 1000}s`)
            await new Promise((resolve) => { retryTimer = setTimeout(resolve, delayMs) })
            continue
          }
          throw new Error(`${label} returned no usable result\n${error.message}`)
        } finally {
          activeCleanups.delete(sigCleanup)
        }
      }
      const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'converge-'))
      let child = null, retryTimer = null, signaled = false
      const cleanup = (sig) => {
        signaled = true
        if (retryTimer) clearTimeout(retryTimer)
        if (child?.pid) try { process.kill(-child.pid, sig) } catch {}
        fs.rmSync(dir, { recursive: true, force: true })
      }
      activeCleanups.add(cleanup)
      let errTail = ''
      try {
        const spec = path.join(dir, 'schema.json'), out = path.join(dir, 'answer.json')
        fs.writeFileSync(spec, JSON.stringify(schema, strictSchema))
        console.error(`${label} (${id}, ${effort})${attempt ? ' [retry]' : ''}`)
        child = spawn('codex', ['exec', '--ephemeral', '-C', args.wt, '-m', id,
          '-c', `model_reasoning_effort="${effort}"`, ...sandboxArgs,
          '--output-schema', spec, '-o', out, '-'], { stdio: ['pipe', 'ignore', 'pipe'], detached: true, timeout: 3 * 3600000 })
        child.stderr.setEncoding('utf8')
        child.stderr.on('data', (chunk) => {
          process.stderr.write(chunk)
          errTail += chunk
          if (errTail.length > 16384) errTail = errTail.slice(-8192)
        })
        child.stdin.on('error', () => { if (child.pid) try { process.kill(-child.pid, 'SIGTERM') } catch {} })
        child.stdin.end(`You are one step inside converge-pr. Do not start another workflow or delegate. Use 0 for an unknown line and "" for inapplicable text fields.\n${prompt}`)
        const [code, signal] = await once(child, 'close')
        if (signal) signaled = true
        if (code === 0) return JSON.parse(fs.readFileSync(out, 'utf8'))
        throw new Error(`${label} failed (${signal || code})`)
      } catch (error) {
        const untouched = initial !== null && wtState() === initial
        if (attempt === 0 && !signaled && untouched && LIMIT.test(errTail)) {
          const m = errTail.match(/(?:retry[- ]after|try again in)\D{0,10}(\d+)\s*(?:s|sec|second)/i)
          const delayMs = Math.min(30, Math.max(1, Number(m?.[1] || 2))) * 1000
          console.error(`${label} hit rate limit; retrying once in ${delayMs / 1000}s`)
          await new Promise((resolve) => { retryTimer = setTimeout(resolve, delayMs) })
          continue
        }
        throw new Error(`${label} returned no usable result\n${error.message}`)
      } finally {
        activeCleanups.delete(cleanup)
        fs.rmSync(dir, { recursive: true, force: true })
      }
    }
  }
  const result = await run(args, agent, parallel, console.error, console.error, host)
  if (result.handBack?.startsWith('failed: fetch base failed')) {
    console.error('Check access to Git, the network, gh and standalone codex exec. Parent session grants do not carry over.')
  }
  console.log(JSON.stringify(result))
  if (!result.ready) process.exitCode = 1
}

main().catch(error => {
  console.error(error.message)
  process.exitCode = 2
})
