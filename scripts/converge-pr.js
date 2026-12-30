#!/usr/bin/env node
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')
const { once } = require('node:events')
const t3 = require(path.join(__dirname, 't3-delegate.js'))

// Semantic role routing backed by models.json (and optional profile overrides via args.profile or AGENT_WORKFLOWS_PROFILE):
// - execute (fixers) uses the active profile's execute role (default: Claude Opus via T3, falling back to Astra on strict
//   Claude usage limits or outside T3).
// - reviewRisky / judge / arbiter / closure follow the active profile's reviewRisky/judge roles (default: Opus; Astra under
//   neon-opus) with fallback along reviewFallback / Codex judge on strict Claude usage limits or outside T3.
const uniqueChain = (xs) => xs.filter((m, i) => m && xs.findIndex((o) => o?.id === m.id && o?.driver === m.driver) === i)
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
  const profile = t3.resolveProfile(args.profile)
  if (profile.active && profile.error) throw new Error(profile.error)
  const allowed = t3.effectiveAllowedModels(args.models)
  if (allowed.active && allowed.error) throw new Error(allowed.error)
  const EXECUTE = t3.findModel(profile.roles.execute)
  const JUDGE_PRIMARY = t3.findModel(profile.roles.judge)
  const RISKY_PRIMARY = t3.findModel(profile.roles.reviewRisky)
  const FALLBACK_MODELS = (profile.roles.reviewFallback || []).map((k) => t3.findModel(k)).filter(Boolean)
  const CODEX_JUDGE = [profile.roles.judge, ...(profile.roles.reviewFallback || [])]
    .map((k) => t3.findModel(k))
    .find((m) => m?.driver === 'codex')
  const ROLE_POLICY = {
    execute: { mode: 'worktree-write', t3Role: 'implementation', readOnly: false, verifyUntouched: false, chain: EXECUTE?.driver === 'codex' ? uniqueChain([EXECUTE]) : uniqueChain([EXECUTE, CODEX_JUDGE]) },
    reviewRisky: { mode: 'read-only', t3Role: 'review', readOnly: true, verifyUntouched: true, chain: uniqueChain([RISKY_PRIMARY, ...FALLBACK_MODELS]) },
    judge: { mode: 'read-only', t3Role: 'review', readOnly: true, verifyUntouched: true, chain: uniqueChain([JUDGE_PRIMARY, CODEX_JUDGE]) },
    arbiter: { mode: 'read-only', t3Role: 'review', readOnly: true, verifyUntouched: true, chain: uniqueChain([JUDGE_PRIMARY, CODEX_JUDGE]) },
    closure: { mode: 'isolated-worktree', t3Role: 'review', readOnly: false, verifyUntouched: true, chain: uniqueChain([JUDGE_PRIMARY, CODEX_JUDGE]) },
  }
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
  const executedModels = new Map()
  const quotaFallbacks = []
  const resolveModelTarget = (m) => {
    if (!t3Caps || !m) return null
    const claude = m.driver === 'claudeAgent'
    return t3.resolveTarget(t3Caps, { driverKinds: [m.driver], model: m.id, effort: m.effort, allowAnyDriver: claude })
  }
  const reviewChain = t3.filterChain(uniqueChain([t3.findModel(profile.roles.reviewPrimary), ...FALLBACK_MODELS]), allowed)
  const primaryId = reviewChain[0]?.id || ''
  // Dual review is triggered strictly by explicit deep: true or risky paths, never blindly from a profile.
  const profileDualReview = false
  const roleChain = (role) => {
    const policy = ROLE_POLICY[role]
    if (!policy) throw new Error(`Unknown semantic role: ${role}`)
    const filtered = t3.filterChain(policy.chain, allowed)
    // When multiple models are allowed and deep review would otherwise duplicate the primary model, prefer a distinct allowed model first.
    if (role === 'reviewRisky' && allowed.active && allowed.entries.length > 1 && primaryId && filtered[0]?.id === primaryId) {
      const others = filtered.filter((m) => m.id !== primaryId)
      const fallbackOthers = others.length ? others : allowed.entries.filter((m) => m.id !== primaryId)
      return uniqueChain([...fallbackOthers, ...filtered])
    }
    return filtered
  }
  const resolveRolePlan = (role) => {
    const policy = ROLE_POLICY[role]
    if (!policy) throw new Error(`Unknown semantic role: ${role}`)
    const entries = []
    for (const m of roleChain(role)) {
      const t3Target = resolveModelTarget(m)
      if (t3Target) {
        entries.push({ model: m, t3Target, kind: 't3' })
      } else if (m.driver === 'codex') {
        entries.push({ model: m, t3Target: null, kind: 'codex-cli' })
      }
    }
    return { policy, entries }
  }
  const canRunRoleInT3 = (role) => resolveRolePlan(role).entries[0]?.kind === 't3'
  const canRunRole = (role) => resolveRolePlan(role).entries.length > 0
  const roleConfig = Object.fromEntries(Object.keys(ROLE_POLICY).map((role) => {
    const { policy, entries } = resolveRolePlan(role)
    return [role, {
      mode: policy.mode,
      chain: entries.map((e) => ({ id: e.model.id, driver: e.model.driver, effort: e.model.effort, kind: e.kind, provider: e.t3Target?.providerInstanceId || '' })),
    }]
  }))
  const defaultDeepEntry = resolveRolePlan('reviewRisky').entries[0]
  const riskyChain = roleChain('reviewRisky')
  const gitDir = (() => {
    if (!args.wt) return ''
    const g = spawnSync('git', ['-C', args.wt, 'rev-parse', '--absolute-git-dir'], { encoding: 'utf8' })
    return g.status === 0 ? g.stdout.trim() : ''
  })()
  const readJson = (filePath) => {
    if (!gitDir) throw new Error('gitDir unavailable for readJson')
    const baseDir = fs.realpathSync(gitDir)
    const resolved = fs.realpathSync(filePath)
    if (resolved !== baseDir && !resolved.startsWith(`${baseDir}${path.sep}`)) {
      throw new Error(`refusing to read JSON outside git directory: ${filePath}`)
    }
    return JSON.parse(fs.readFileSync(resolved, 'utf8'))
  }
  const primaryModel = reviewChain[0] || null
  const primaryPreflight = !primaryModel
    ? '{ echo "no allowed review model"; exit 1; }'
    : resolveModelTarget(primaryModel)
      ? ''
      : primaryModel.driver === 'codex'
        ? 'command -v codex > /dev/null || { echo "codex is not installed"; exit 1; }'
        : primaryModel.driver === 'claudeAgent'
          ? 'command -v claude > /dev/null || { echo "claude is not installed"; exit 1; }'
          : `{ echo ${JSON.stringify(`${primaryModel.label} requires T3 Code`)}; exit 1; }`
  const host = {
    scripts: __dirname,
    profile: profile.active ? profile.name : '',
    defaultDeep: profileDualReview,
    primary: reviewChain[0]?.id || '',
    deep: defaultDeepEntry ? defaultDeepEntry.model.id : (riskyChain[0]?.id || ''),
    deepFallback: riskyChain[1]?.id || '',
    riskyId: RISKY_PRIMARY.id,
    risky: (riskyChain[0] || RISKY_PRIMARY).label,
    allowedModels: allowed.active ? allowed.canonical : '',
    singleModel: allowed.single ? { id: allowed.single.id, label: allowed.single.label, key: allowed.single.key } : null,
    canRunRoleInT3,
    canRunRole,
    primaryPreflight,
    roleConfig,
    actualModel: (label) => executedModels.get(label) || '',
    quotaFallbacks: () => [...quotaFallbacks],
    readJson,
    sh: runShell,
  }
  const wtState = () => {
    if (!args.wt) return ''
    const h = spawnSync('git', ['-C', args.wt, 'rev-parse', 'HEAD'], { encoding: 'utf8' })
    const s = spawnSync('git', ['-C', args.wt, 'status', '--porcelain', '--untracked-files=all'], { encoding: 'utf8' })
    return h.status === 0 && s.status === 0 ? `${h.stdout.trim()}\n${s.stdout}` : null
  }
  const unsettledDir = gitDir ? path.join(gitDir, 'converge-unsettled') : ''
  const entryPath = (key) => path.join(unsettledDir, `${String(key || 'task').replace(/[^a-zA-Z0-9._-]/g, '_')}.json`)
  const recordUnsettled = (taskId = '', key = '') => {
    if (!unsettledDir) return
    fs.mkdirSync(unsettledDir, { recursive: true })
    const target = entryPath(key || taskId || `${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}`)
    const tmp = `${target}.${process.pid}.tmp`
    fs.writeFileSync(tmp, JSON.stringify({ key, taskId }))
    fs.renameSync(tmp, target)
  }
  const clearUnsettledKey = (key) => {
    if (!unsettledDir || !key) return
    fs.rmSync(entryPath(key), { force: true })
  }
  const checkUnsettled = () => {
    if (!unsettledDir || !fs.existsSync(unsettledDir)) return
    const remaining = []
    for (const name of fs.readdirSync(unsettledDir)) {
      if (!name.endsWith('.json')) continue
      const file = path.join(unsettledDir, name)
      let pendingId = ''
      try {
        pendingId = JSON.parse(fs.readFileSync(file, 'utf8')).taskId || ''
      } catch (err) {
        if (err?.code === 'ENOENT') continue
      }
      const settled = pendingId && t3.isAvailable() && (() => {
        const st = t3.callToolSync('task_status', { taskId: pendingId }, { timeout: 5000 })
        return Boolean(st.ok && t3.isTaskDone(st.data))
      })()
      if (settled) fs.rmSync(file, { force: true })
      else remaining.push(pendingId || 'unknown')
    }
    if (remaining.length) {
      throw Object.assign(new Error(`previous T3 task(s) ${remaining.join(', ')} in ${args.wt} have unconfirmed cancellation; retry once settled`), { settled: false })
    }
  }
  checkUnsettled()
  const agent = async (prompt, { label, role, schema }) => {
    const { policy, entries } = resolveRolePlan(role)
    if (!entries.length) throw new Error(`No runnable provider or CLI for role ${role} (${label})`)
    const { mode, t3Role, readOnly, verifyUntouched } = policy
    // workspace-write protects .git, blocking git commit (fixer) and git worktree add (closure).
    const sandboxArgs = readOnly ? ['--sandbox', 'read-only'] : ['--sandbox', 'danger-full-access']
    const initial = wtState()
    const checkUntouched = () => {
      if (verifyUntouched && (initial === null || wtState() !== initial)) {
        const msg = `worktree changed during ${mode} task`
        console.error(`${label}: ${msg}`)
        throw new Error(msg)
      }
    }
    let lastError = null
    for (let idx = 0; idx < entries.length; idx++) {
      const entry = entries[idx]
      const { model: m, t3Target } = entry
      const refusal = t3.modelRefusal(m.id, process.env, args.models)
      if (refusal) {
        // The workflow reports only that the step was interrupted.
        console.error(`${label}: ${refusal}`)
        throw new Error(`${label} returned no usable result\n${refusal}`)
      }
      const isClaude = m.driver === 'claudeAgent'
      const hasFallback = idx + 1 < entries.length
      let fellBack = false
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
            console.error(`${label} (t3:${t3Target.providerInstanceId}/${t3Target.model}, ${m.effort}, ${mode})${attempt ? ' [retry]' : ''}`)
            const res = await t3.runTaskAsync({
              target: t3Target,
              prompt: `You are one step inside converge-pr. Use 0 for an unknown line and "" for inapplicable text fields.\n${prompt}`,
              schema,
              role: t3Role,
              title: `converge-pr: ${label}`,
              cwd: args.wt,
              readOnly,
              mode,
              allowedModels: args.models,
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
            checkUntouched()
            if (res.ok) {
              executedModels.set(label, res.raw?.executedModel || res.raw?.model || t3Target.model)
              return res.result
            }
            errTail = res.text || res.error || ''
            const claudeLimited = isClaude && ['failed', 'error'].includes(res.status) && t3.isClaudeUsageLimit(errTail)
            throw Object.assign(new Error(`${label} failed (${res.status}: ${res.error})`), { settled: res.settled !== false, claudeLimited })
          } catch (error) {
            const untouched = initial !== null && wtState() === initial
            if (error.claudeLimited && hasFallback && !signaled && error.settled !== false && untouched) {
              console.error(`${label}: ${m.label} hit usage limit; falling back to ${entries[idx + 1].model.label}`)
              quotaFallbacks.push(`${label}: ${m.label} -> ${entries[idx + 1].model.label} (usage limit)`)
              lastError = error
              fellBack = true
              break
            }
            if (attempt === 0 && !signaled && error.settled !== false && untouched && !error.claudeLimited && LIMIT.test(errTail)) {
              const match = errTail.match(/(?:retry[- ]after|try again in)\D{0,10}(\d+)\s*(?:s|sec|second)/i)
              const delayMs = Math.min(30, Math.max(1, Number(match?.[1] || 2))) * 1000
              console.error(`${label} hit rate limit; retrying once in ${delayMs / 1000}s`)
              await new Promise((resolve) => { retryTimer = setTimeout(resolve, delayMs) })
              continue
            }
            throw new Error(`${label} returned no usable result\n${error.message}`)
          } finally {
            activeCleanups.delete(sigCleanup)
          }
        }
        // Standalone fallback runs only Codex models (never pass a Claude ID to codex exec).
        if (m.driver !== 'codex') throw new Error(`Cannot run non-Codex model ${m.id} via codex exec`)
        checkUnsettled()
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'converge-'))
        let child = null, retryTimer = null, signaled = false
        const cleanup = (sig) => {
          signaled = true
          if (retryTimer) clearTimeout(retryTimer)
          if (child?.pid) try { process.kill(-child.pid, sig) } catch {}
          fs.rmSync(dir, { recursive: true, force: true })
        }
        activeCleanups.add(cleanup)
        let errTail = '', exitCode = null
        try {
          const spec = path.join(dir, 'schema.json'), out = path.join(dir, 'answer.json')
          fs.writeFileSync(spec, JSON.stringify(schema, strictSchema))
          console.error(`${label} (${m.id}, ${m.effort}, ${mode})${attempt ? ' [retry]' : ''}`)
          child = spawn('codex', ['exec', '--ephemeral', '-C', args.wt, '-m', m.id,
            '-c', `model_reasoning_effort="${m.effort}"`, ...sandboxArgs,
            '--output-schema', spec, '-o', out, '-'], { stdio: ['pipe', 'ignore', 'pipe'], detached: true, timeout: 3 * 3600000 })
          child.stderr.setEncoding('utf8')
          child.stderr.on('data', (chunk) => {
            process.stderr.write(chunk)
            errTail += chunk
            if (errTail.length > 16384) errTail = errTail.slice(-8192)
          })
          child.stdin.on('error', () => { if (child.pid) try { process.kill(-child.pid, 'SIGTERM') } catch {} })
          child.stdin.end(`You are one step inside converge-pr. Do not start another workflow or delegate. Use 0 for an unknown line and "" for inapplicable text fields.\n${prompt}`)
          const exited = once(child, 'exit')
          const closed = once(child, 'close')
          closed.catch(() => {})
          const [code, signal] = await exited
          exitCode = code
          if (signal) signaled = true
          if (child?.pid && (signal || code !== 0)) {
            try { process.kill(-child.pid, 'SIGTERM') } catch {}
          }
          let drained = false
          await Promise.race([
            closed.then(() => { drained = true }),
            new Promise((resolve) => setTimeout(resolve, 1000).unref()),
          ])
          if (!drained) {
            if (child?.pid) try { process.kill(-child.pid, 'SIGKILL') } catch {}
            child.stderr?.destroy()
          }
          checkUntouched()
          if (code === 0) {
            executedModels.set(label, m.id)
            return JSON.parse(fs.readFileSync(out, 'utf8'))
          }
          throw new Error(`${label} failed (${signal || code})`)
        } catch (error) {
          const untouched = initial !== null && wtState() === initial
          if (attempt === 0 && !signaled && untouched && LIMIT.test(errTail)) {
            const match = errTail.match(/(?:retry[- ]after|try again in)\D{0,10}(\d+)\s*(?:s|sec|second)/i)
            const delayMs = Math.min(30, Math.max(1, Number(match?.[1] || 2))) * 1000
            console.error(`${label} hit rate limit; retrying once in ${delayMs / 1000}s`)
            await new Promise((resolve) => { retryTimer = setTimeout(resolve, delayMs) })
            continue
          }
          throw new Error(`${label} returned no usable result\n${error.message}`)
        } finally {
          if (child?.pid && (signaled || exitCode !== 0)) {
            try { process.kill(-child.pid, 'SIGTERM') } catch {}
          }
          activeCleanups.delete(cleanup)
          fs.rmSync(dir, { recursive: true, force: true })
        }
      }
      if (!fellBack) break
    }
    throw new Error(`${label} returned no usable result\n${lastError?.message || 'no fallback succeeded'}`)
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
