'use strict'
// Routes model calls through T3 Code's acp-mcp-call (orchestrator_capabilities,
// delegate_task, task_status, task_cancel) when running inside a T3 Code session.
// Outside T3 Code (or when no enabled T3 provider matches), callers fall back to
// the standalone codex/claude CLIs.
const crypto = require('node:crypto')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')

// models.json at the repo root is the only place model IDs, efforts and labels live.
const { models: MODELS, roles: ROLES, profiles: PROFILES } = require(path.join(__dirname, '..', 'models.json'))
const MODEL_ENTRIES = Object.entries(MODELS).map(([key, m]) => ({ ...m, key }))
const model = (role) => MODELS[ROLES[role]]
const EFFORT_OPTION_IDS = ['reasoningEffort', 'effort', 'reasoning_effort', 'thought_level']
const TERMINAL_STATUSES = new Set(['completed', 'failed', 'error', 'cancelled', 'interrupted', 'timed_out'])
const sleepAsync = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function findModel(token) {
  if (Object.hasOwn(MODELS, token)) return { ...MODELS[token], key: token }
  return MODEL_ENTRIES.find((m) => m.id === token) || null
}

// Resolve an optional models.json profile (explicit --profile / args.profile overrides AGENT_WORKFLOWS_PROFILE).
// Empty AGENT_WORKFLOWS_PROFILE clears the env var (matching AGENT_WORKFLOWS_ALLOWED_MODELS); whitespace-only env values,
// explicit blank args, and unknown names fail closed so a typo never silently falls back to default routing.
function resolveProfile(explicitName, env = process.env) {
  const hasExplicit = explicitName !== undefined && explicitName !== null
  const envRaw = env?.AGENT_WORKFLOWS_PROFILE
  const raw = hasExplicit ? explicitName : (envRaw !== undefined && envRaw !== '' ? envRaw : '')
  if (!hasExplicit && !raw) {
    return { active: false, name: '', roles: { ...ROLES }, profile: null, error: '' }
  }
  if (typeof raw !== 'string' || !raw.trim()) {
    return { active: true, name: '', roles: { ...ROLES }, profile: null, error: 'profile must be a non-empty models.json profile name' }
  }
  const name = raw.trim()
  if (!Object.hasOwn(PROFILES, name)) {
    return { active: true, name, roles: { ...ROLES }, profile: null, error: `unknown profile: ${name} (available: ${Object.keys(PROFILES).join(', ')})` }
  }
  const profile = PROFILES[name]
  return { active: true, name, roles: { ...ROLES, ...profile }, profile, error: '' }
}

// Parse a comma-separated string or string array of models.json keys or exact model IDs.
// Empty, blank, trailing-comma or unknown entries fail closed (allow nothing) so a typo cannot open the lock.
function parseModelList(spec) {
  if (spec === undefined || spec === null) return { active: false, entries: null, ids: null, invalid: [], raw: '' }
  let rawItems, rawText
  if (Array.isArray(spec)) {
    if (!spec.every((x) => typeof x === 'string')) return { active: true, entries: [], ids: new Set(), invalid: ['non-string entry'], raw: JSON.stringify(spec) }
    rawItems = spec.flatMap((s) => s.split(',')).map((s) => s.trim())
    rawText = spec.join(',')
  } else if (typeof spec === 'string') {
    if (spec === '') return { active: false, entries: null, ids: null, invalid: [], raw: '' }
    rawItems = spec.split(',').map((s) => s.trim())
    rawText = spec
  } else {
    return { active: true, entries: [], ids: new Set(), invalid: ['invalid model list'], raw: String(spec) }
  }
  const entries = [], seen = new Set(), invalid = []
  for (const token of rawItems) {
    if (!token) { invalid.push('empty'); continue }
    const m = findModel(token)
    if (!m) { invalid.push(token); continue }
    if (!seen.has(m.id)) { seen.add(m.id); entries.push(m) }
  }
  if (!rawItems.length || invalid.length) return { active: true, entries: [], ids: new Set(), invalid: invalid.length ? invalid : ['empty'], raw: rawText }
  return { active: true, entries, ids: seen, invalid: [], raw: rawText }
}

// Combine an optional explicit --models / args.models list with AGENT_WORKFLOWS_ALLOWED_MODELS from env.
// When both are set, take their intersection so a workflow argument can narrow a session lock but never widen it.
function effectiveAllowedModels(explicitSpec, env = process.env) {
  const envRaw = env?.AGENT_WORKFLOWS_ALLOWED_MODELS
  const hasExplicit = explicitSpec !== undefined && explicitSpec !== null
  const envParsed = envRaw !== undefined && envRaw !== '' ? parseModelList(envRaw) : { active: false }
  const expParsed = hasExplicit ? parseModelList(explicitSpec === '' ? ' ' : explicitSpec) : { active: false }
  if (!envParsed.active && !expParsed.active) {
    return { active: false, entries: null, ids: null, invalid: [], canonical: '', single: null, error: '' }
  }
  const invalid = [...(envParsed.invalid || []), ...(expParsed.invalid || [])]
  let entries = []
  if (envParsed.active && expParsed.active) {
    entries = invalid.length ? [] : expParsed.entries.filter((m) => envParsed.ids.has(m.id))
  } else {
    entries = invalid.length ? [] : (expParsed.active ? expParsed.entries : envParsed.entries)
  }
  const ids = new Set(entries.map((m) => m.id))
  const canonical = entries.length ? [...ids].sort().join(',') : 'EMPTY'
  const single = entries.length === 1 ? entries[0] : null
  const error = invalid.length
    ? `invalid model allowlist (${invalid.join(', ')})`
    : !entries.length
      ? `no allowed models remain${envParsed.active && expParsed.active ? ' after intersecting models with AGENT_WORKFLOWS_ALLOWED_MODELS' : ''}`
      : ''
  return { active: true, entries, ids, invalid, canonical, single, error }
}

function filterChain(defaultChain, allowed) {
  if (!allowed?.active) return defaultChain
  if (!allowed.entries?.length) return []
  const kept = defaultChain.filter((m) => m && allowed.ids.has(m.id))
  return kept.length ? kept : allowed.entries
}

// Why the active model allowlist forbids this model ID, or '' if it may run.
function modelRefusal(id, env = process.env, explicitSpec = undefined) {
  const allowed = effectiveAllowedModels(explicitSpec, env)
  if (!allowed.active || allowed.ids.has(id)) return ''
  if (allowed.error) return `model ${id || 'unknown'} refused: ${allowed.error}`
  return `model ${id || 'unknown'} is not in allowed models (${[...allowed.ids].join(', ')})`
}

function isAvailable(env = process.env) {
  if (env.AGENT_WORKFLOWS_NO_T3 === '1') return false
  if (env.T3_ACP_MCP_CALL) return true
  return Boolean(env.T3_ACP_MCP_NODE && env.T3_ACP_MCP_ENDPOINT && env.T3_ACP_MCP_AUTHORIZATION)
}

function mcpCommand(toolName, payload, env = process.env) {
  const json = JSON.stringify(payload)
  if (env.T3_ACP_MCP_CALL) {
    const input = json.replace(/[^\x00-\x7f]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'))
    return { cmd: env.T3_ACP_MCP_CALL, args: [toolName, '-'], input, env }
  }
  const args = [
    ...(env.T3_ACP_MCP_ENTRYPOINT ? [env.T3_ACP_MCP_ENTRYPOINT] : []),
    'acp-mcp-call',
    toolName,
    '-',
  ]
  return { cmd: env.T3_ACP_MCP_NODE, args, input: json, env: { ...env, ELECTRON_RUN_AS_NODE: '1' } }
}

function parseMcpOutput(stdout, stderr, status) {
  if (status !== 0) return { ok: false, error: (stderr || stdout || `exit ${status}`).trim() }
  let parsed
  try {
    parsed = JSON.parse(String(stdout || '').trim())
  } catch (err) {
    return { ok: false, error: `invalid JSON from acp-mcp-call: ${err.message}` }
  }
  const textFromContent = Array.isArray(parsed?.content)
    ? parsed.content.filter((c) => c?.type === 'text' && typeof c.text === 'string').map((c) => c.text).join('\n').trim()
    : ''
  if (parsed?.isError) {
    return { ok: false, rejected: true, error: textFromContent || JSON.stringify(parsed.structuredContent ?? parsed) }
  }
  if (parsed && typeof parsed === 'object' && 'structuredContent' in parsed && parsed.structuredContent != null) {
    return { ok: true, data: parsed.structuredContent }
  }
  if (textFromContent) {
    try {
      return { ok: true, data: JSON.parse(textFromContent) }
    } catch {
      return { ok: true, data: { text: textFromContent } }
    }
  }
  return { ok: true, data: parsed }
}

function callToolSync(toolName, payload, { env = process.env, timeout = 30000 } = {}) {
  const spec = mcpCommand(toolName, payload, env)
  const r = spawnSync(spec.cmd, spec.args, {
    encoding: 'utf8',
    maxBuffer: 1 << 26,
    input: spec.input,
    env: spec.env,
    timeout,
  })
  if (r.error) return { ok: false, error: r.error.message }
  return parseMcpOutput(r.stdout, r.stderr, r.status ?? 1)
}

function callToolAsync(toolName, payload, { env = process.env, timeout = 30000, onLateCancel } = {}) {
  const spec = mcpCommand(toolName, payload, env)
  return new Promise((resolve) => {
    const child = spawn(spec.cmd, spec.args, {
      // A group signal must let the launcher return the task id for cancellation.
      detached: toolName === 'delegate_task',
      stdio: [spec.input !== undefined ? 'pipe' : 'ignore', 'pipe', 'pipe'],
      env: spec.env,
    })
    let stdout = '', stderr = '', done = false, spawnFailed = false
    let resolveClosed
    const closed = new Promise((r) => { resolveClosed = r })
    const finish = (res) => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolve(res)
    }
    const timer = setTimeout(() => {
      // A late launcher reply is the only way to cancel an accepted task.
      if (toolName !== 'delegate_task') try { child.kill('SIGTERM') } catch {}
      finish({ ok: false, timedOut: true, closed, error: `${toolName} timed out after ${timeout}ms` })
    }, timeout)
    timer.unref()
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', (chunk) => { stdout += chunk })
    child.stderr.on('data', (chunk) => { stderr += chunk })
    child.on('error', (err) => {
      spawnFailed = true
      resolveClosed({ settled: true, taskId: '' })
      finish({ ok: false, rejected: true, error: err.message })
    })
    child.on('close', async (code) => {
      if (spawnFailed) return
      const reply = parseMcpOutput(stdout, stderr, code ?? 1)
      let lateResult = { settled: true, taskId: reply.data?.taskId || '' }
      if (done && toolName === 'delegate_task') {
        if (reply.data?.taskId) {
          const taskId = reply.data.taskId
          const res = callToolSync('task_cancel', { taskId, reason: 'timed out' }, { env, timeout: 10000 })
          let settled = Boolean(res.ok && res.data?.cancelled === true)
          for (let i = 0; !settled && i < 3; i++) {
            await sleepAsync(200)
            const st = callToolSync('task_status', { taskId }, { env, timeout: 5000 })
            if (st.ok && isTaskDone(st.data)) settled = true
          }
          lateResult = { settled, taskId }
        } else {
          lateResult = { settled: Boolean(reply.rejected), taskId: '' }
        }
        if (onLateCancel) onLateCancel(lateResult)
      }
      resolveClosed(lateResult)
      finish(reply)
    })
    if (spec.input !== undefined) {
      child.stdin.on('error', () => {})
      child.stdin.end(spec.input)
    }
  })
}

function pickEffortOption(modelEntry, driverKind, effort) {
  if (!effort) return {}
  if (Array.isArray(modelEntry?.options)) {
    for (const id of EFFORT_OPTION_IDS) {
      const opt = modelEntry.options.find((o) => o?.id === id && (!Array.isArray(o.values) || o.values.includes(effort)))
      if (opt) return { [opt.id]: effort }
    }
    if (modelEntry.options.some((o) => EFFORT_OPTION_IDS.includes(o?.id))) return {}
  }
  if (driverKind === 'codex') return { reasoningEffort: effort }
  if (driverKind === 'claudeAgent') return { effort }
  return {}
}

function resolveTarget(caps, { driverKinds = [], model, effort = 'high', allowAnyDriver = false }) {
  const providers = (caps?.providers || []).filter((p) => p?.canRunChildTask)
  const findModel = (p) => (p.models || []).find((m) => m?.id === model)
  for (const kind of driverKinds) {
    const matching = providers.filter((p) => p.driverKind === kind)
    const exact = matching.find((p) => findModel(p))
    if (exact) {
      return {
        providerInstanceId: exact.providerInstanceId,
        driverKind: exact.driverKind,
        model,
        options: pickEffortOption(findModel(exact), exact.driverKind, effort),
      }
    }
  }
  if (allowAnyDriver) {
    const exact = providers.find((p) => findModel(p))
    if (exact) {
      return {
        providerInstanceId: exact.providerInstanceId,
        driverKind: exact.driverKind,
        model,
        options: pickEffortOption(findModel(exact), exact.driverKind, effort),
      }
    }
  }
  return null
}

function matchesSchema(value, schema) {
  if (!schema || typeof schema !== 'object') return true
  if (schema.enum && !schema.enum.includes(value)) return false
  switch (schema.type) {
    case 'string':
      return typeof value === 'string'
    case 'boolean':
      return typeof value === 'boolean'
    case 'number':
      return typeof value === 'number' && Number.isFinite(value)
    case 'integer':
      return typeof value === 'number' && Number.isInteger(value)
    case 'array':
      return Array.isArray(value) && (!schema.items || value.every((item) => matchesSchema(item, schema.items)))
    case 'object': {
      if (!value || typeof value !== 'object' || Array.isArray(value)) return false
      const req = schema.required || []
      for (const k of req) {
        if (!Object.prototype.hasOwnProperty.call(value, k)) return false
      }
      if (schema.additionalProperties === false && Object.keys(value).some(k => !Object.hasOwn(schema.properties || {}, k))) return false
      if (schema.properties) {
        for (const [k, propSchema] of Object.entries(schema.properties)) {
          if (Object.prototype.hasOwnProperty.call(value, k) && !matchesSchema(value[k], propSchema)) return false
        }
      }
      return true
    }
    default:
      return true
  }
}

const PARSE_FAILED = Symbol('parse_failed')

function tryParseJson(text) {
  try {
    return JSON.parse(text)
  } catch {
    return PARSE_FAILED
  }
}

function lastJsonBlock(text) {
  let candidate = ''
  let depth = 0, start = -1, inString = false, escaped = false
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (inString) {
      if (escaped) escaped = false
      else if (ch === '\\') escaped = true
      else if (ch === '"') inString = false
      continue
    }
    if (depth && ch === '"') {
      inString = true
    } else if (ch === '{' || ch === '[') {
      if (depth === 0) start = i
      depth++
    } else if (ch === '}' || ch === ']') {
      if (depth > 0) {
        depth--
        if (depth === 0 && start >= 0) {
          candidate = text.slice(start, i + 1)
          start = -1
        }
      }
    }
  }
  return depth ? null : candidate
}

function extractJson(text, validate = () => true) {
  if (typeof text !== 'string' || !text.trim()) return null
  const trimmed = text.trim()
  const direct = tryParseJson(trimmed)
  if (direct !== PARSE_FAILED) return direct !== null && validate(direct) ? direct : null
  const fence = [...trimmed.matchAll(/```(?:json)?[ \t]*\r?\n([\s\S]*?)```/gi)].at(-1)
  const tail = fence ? trimmed.slice(fence.index + fence[0].length) : trimmed
  const tailTrim = tail.trim()
  const tailLastLine = tailTrim ? tailTrim.split(/\r?\n/).at(-1).trim() : ''
  const tailDirect = tailTrim ? tryParseJson(tailTrim) : PARSE_FAILED
  const tailLineParsed = tailLastLine ? tryParseJson(tailLastLine) : PARSE_FAILED
  const hasTailJson = Boolean(tailTrim && (/[{\[]/.test(tailTrim) || tailDirect !== PARSE_FAILED || tailLineParsed !== PARSE_FAILED))
  const final = fence && !hasTailJson
    ? tryParseJson(fence[1])
    : tailDirect !== PARSE_FAILED
      ? tailDirect
      : /[{\[]/.test(tailTrim)
        ? tryParseJson(lastJsonBlock(tail))
        : tailLineParsed
  return final !== PARSE_FAILED && final !== null && validate(final) ? final : null
}

function isClaudeUsageLimit(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return false
  const trimmed = raw.trim()
  const message = trimmed.replace(/ · resets [^\r\n]+$/i, '')
  const usageLimit = /^(?:(?:API Error: 429 )?(?:Claude(?: AI)?|Opus) |Your )?usage limit(?: (?:has been )?(?:reached|exceeded))?[.!]?$/i
  const accountLimit = /^you(?:['’]ve| have)? (?:hit|reached|exceeded) your (?:(?:session|weekly|daily|monthly|5-hour) (?:Opus )?(?:usage )?|Opus (?:usage )?|usage )limit[.!]?$/i
  const resetNotice = /^you['’]ve hit your limit · resets [^\r\n]+$/i
  return usageLimit.test(message) || accountLimit.test(message) || resetNotice.test(trimmed)
}

function buildTaskPrompt(prompt, schema, { cwd, readOnly, mode } = {}) {
  const effectiveMode = mode || (readOnly ? 'read-only' : (schema?.properties?.results ? 'isolated-worktree' : 'worktree-write'))
  const header = []
  if (cwd && effectiveMode === 'isolated-worktree') {
    header.push(`Verify ${cwd} without changing it. Create, modify and remove only the temporary detached worktree requested below. Use git -C with the appropriate worktree.`)
  } else if (cwd) {
    header.push(`Work ONLY in ${cwd}. Use \`git -C ${JSON.stringify(cwd)}\` for git commands and do not inspect or modify files outside ${cwd}.`)
  }
  if (cwd && (effectiveMode === 'isolated-worktree' || effectiveMode === 'worktree-write' || schema?.properties?.verdict)) {
    header.push('You may also read the referenced finding reports in the Git directory, even when it is outside this checkout.')
  }
  if (effectiveMode === 'read-only') {
    header.push('Read-only step: never edit, create, or delete any file, never commit or push, and never start another workflow or delegate.')
  } else {
    header.push('Do not start another workflow or delegate.')
  }
  return `${header.join('\n')}\n\n${prompt}\n\nReturn ONLY a single valid JSON object conforming to this JSON Schema as your final response (no markdown fences and no surrounding prose):\n${JSON.stringify(schema)}`
}

const NON_GIT_WORKSPACE = /\b(?:requires a git repository|not a git repository|no git repository|non-git)\b/i

function isTaskDone(status) {
  if (!status || typeof status !== 'object') return false
  if (status.hasPendingChildRuns || status.workState === 'waiting_for_children' || status.workState === 'working') return false
  if (status.workState === 'result_available') return true
  return TERMINAL_STATUSES.has(status.status) || TERMINAL_STATUSES.has(status.latestTerminalStatus)
}

function extractTaskText(status) {
  if (typeof status?.summary === 'string' && status.summary.trim()) return status.summary
  if (typeof status?.latestTerminalSummary === 'string' && status.latestTerminalSummary.trim()) return status.latestTerminalSummary
  return ''
}

function evaluateCompletedTask(status, validate) {
  const text = extractTaskText(status)
  const st = status?.latestTerminalStatus || status?.status || 'unknown'
  if (st !== 'completed') {
    return { ok: false, timedOut: st === 'timed_out', status: st, error: text || `delegated task ended with status ${st}`, text, raw: status }
  }
  const result = extractJson(text, validate)
  if (!result) {
    return { ok: false, timedOut: false, status: st, error: 'delegated task response did not match required JSON schema', text, raw: status }
  }
  return { ok: true, result, timedOut: false, status: st, error: '', text, raw: status }
}

async function runTaskAsync({ target, prompt, schema, role = 'review', title = 'Agent workflow task', cwd, readOnly = true, mode, allowSharedFallback = false, allowedModels, timeoutMs = 3 * 3600000, validate, env = process.env, pollMs, onCancelRegister, onLateCancel }) {
  const refusal = modelRefusal(target?.model, env, allowedModels)
  if (refusal) return { ok: false, rejected: true, settled: true, timedOut: false, isolation: '', status: 'refused', error: refusal, text: '' }
  const check = (v) => matchesSchema(v, schema) && (!validate || validate(v))
  const deadline = Date.now() + timeoutMs
  const launch = (extra) => {
    const remaining = deadline - Date.now()
    if (remaining <= 0) return Promise.resolve({ ok: false, timedOut: true, error: `timed out after ${Math.round(timeoutMs / 1000)}s` })
    return callToolAsync('delegate_task', {
      task: buildTaskPrompt(prompt, schema, { cwd, readOnly, mode }),
      target: { providerInstanceId: target.providerInstanceId, model: target.model, options: target.options },
      role,
      ...extra,
      title,
      mode: 'async',
      clientRequestId: crypto.randomUUID(),
    }, { env, timeout: Math.min(30000, remaining), onLateCancel })
  }
  let usedSharedFallback = false, cancelled = false, cancelPromise = null
  const starting = (async () => {
    const first = await launch(readOnly ? { isolation: 'worktree' } : {})
    if (cancelled || !readOnly || !allowSharedFallback || first.ok || first.timedOut || !first.rejected || !NON_GIT_WORKSPACE.test(String(first.error || ''))) return first
    usedSharedFallback = true
    return launch({})
  })()
  const isolation = () => (usedSharedFallback ? 'shared-fallback' : (readOnly ? 'worktree' : 'shared'))
  const cancel = (reason) => {
    cancelled = true
    return cancelPromise ||= (async () => {
      // A signal can arrive after T3 accepted the request but before it returned the id.
      const startRes = await starting
      if (startRes?.timedOut && startRes.closed) {
        const late = await startRes.closed
        return Boolean(late?.settled)
      }
      const { data } = startRes || {}
      if (!data?.taskId) {
        if (!startRes?.rejected && onLateCancel) onLateCancel({ settled: false, taskId: '' })
        return Boolean(startRes?.rejected)
      }
      const res = callToolSync('task_cancel', { taskId: data.taskId, reason }, { env, timeout: 10000 })
      if (res.ok && res.data?.cancelled === true) return true
      for (let i = 0; i < 3; i++) {
        await sleepAsync(200)
        const st = callToolSync('task_status', { taskId: data.taskId }, { env, timeout: 5000 })
        if (st.ok && isTaskDone(st.data)) return true
      }
      if (onLateCancel) onLateCancel({ settled: false, taskId: data.taskId })
      return false
    })()
  }
  const unregister = onCancelRegister?.(cancel)
  let polls = 0, keepCancelRegistered = false
  try {
    const start = await starting
    if (start.timedOut) {
      if (start.closed) {
        keepCancelRegistered = true
        start.closed.finally(() => { if (unregister) unregister() })
        return { ok: false, timedOut: true, settled: false, isolation: isolation(), status: 'timed_out', error: start.error, text: '' }
      }
      return { ok: false, timedOut: true, settled: true, isolation: isolation(), status: 'timed_out', error: start.error, text: '' }
    }
    if (!start.ok || !start.data?.taskId) {
      return { ok: false, timedOut: false, settled: Boolean(start.rejected), isolation: isolation(), status: 'start_failed', error: start.error || 'delegate_task returned no taskId', text: start.error || '' }
    }
    const taskId = start.data.taskId
    let cur = start.data
    for (;;) {
      if (cancelled) {
        const settled = await cancel('cancelled')
        return { ok: false, timedOut: false, settled, isolation: isolation(), status: 'cancelled', error: 'cancelled', text: '', taskId }
      }
      if (cur?.hasPendingQuestion || cur?.pendingApproval) {
        const settled = await cancel('blocked on interactive prompt')
        return { ok: false, timedOut: false, settled, isolation: isolation(), status: 'blocked', error: 'delegated task blocked on question or approval', text: '', taskId }
      }
      const remaining = deadline - Date.now()
      if (remaining <= 0) {
        const settled = await cancel('timed out')
        return { ok: false, timedOut: true, settled, isolation: isolation(), status: 'timed_out', error: `timed out after ${Math.round(timeoutMs / 1000)}s`, text: '', taskId }
      }
      if (isTaskDone(cur)) {
        const evaluated = evaluateCompletedTask(cur, check)
        const reported = cur.executedModel || cur.model || ''
        const execRefusal = evaluated.ok && reported ? modelRefusal(reported, env, allowedModels) : ''
        if (execRefusal) {
          return { ok: false, rejected: true, settled: true, timedOut: false, isolation: isolation(), taskId, status: 'refused', error: execRefusal, text: '', raw: cur }
        }
        return { ...evaluated, settled: true, isolation: isolation(), taskId }
      }
      const envPoll = Number(env.T3_DELEGATE_POLL_MS)
      const step = pollMs ?? (envPoll > 0 ? envPoll : (polls < 5 ? 2000 : 5000))
      const bounded = (pollMs != null || envPoll > 0) ? step : Math.max(250, Math.min(step, Math.floor(timeoutMs / 4)))
      await sleepAsync(Math.max(1, Math.min(bounded, remaining)))
      if (cancelled) {
        const settled = await cancel('cancelled')
        return { ok: false, timedOut: false, settled, isolation: isolation(), status: 'cancelled', error: 'cancelled', text: '', taskId }
      }
      if (Date.now() >= deadline) continue
      polls++
      const polled = await callToolAsync('task_status', { taskId }, { env, timeout: Math.max(1, Math.min(30000, deadline - Date.now())) })
      if (Date.now() >= deadline) continue
      if (!polled.ok) {
        const settled = await cancel('task_status failed')
        return { ok: false, timedOut: false, settled, isolation: isolation(), status: 'status_error', error: polled.error, text: polled.error, taskId }
      }
      cur = polled.data
    }
  } finally {
    if (unregister && !keepCancelRegistered) unregister()
  }
}

module.exports = {
  MODELS, ROLES, PROFILES, model,
  findModel,
  resolveProfile,
  parseModelList,
  effectiveAllowedModels,
  filterChain,
  modelRefusal,
  isAvailable,
  callToolSync,
  callToolAsync,
  resolveTarget,
  matchesSchema,
  isTaskDone,
  extractJson,
  isClaudeUsageLimit,
  buildTaskPrompt,
  runTaskAsync,
}
