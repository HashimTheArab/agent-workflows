'use strict'
// Routes model calls through T3 Code's acp-mcp-call (orchestrator_capabilities,
// delegate_task, task_status, task_cancel) when running inside a T3 Code session.
// Outside T3 Code (or when no enabled T3 provider matches), callers fall back to
// the standalone codex/claude CLIs.
const crypto = require('node:crypto')
const { spawn, spawnSync } = require('node:child_process')

const SOL = 'gpt-6.2-sol'
const EFFORT_OPTION_IDS = ['reasoningEffort', 'effort', 'reasoning_effort', 'thought_level']
const TERMINAL_STATUSES = new Set(['completed', 'failed', 'error', 'cancelled', 'interrupted', 'timed_out'])
const sleepSync = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms)
const sleepAsync = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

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
    json,
  ]
  return { cmd: env.T3_ACP_MCP_NODE, args, input: undefined, env: { ...env, ELECTRON_RUN_AS_NODE: '1' } }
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
    return { ok: false, error: textFromContent || JSON.stringify(parsed.structuredContent ?? parsed) }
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

function callToolAsync(toolName, payload, { env = process.env, timeout = 30000 } = {}) {
  const spec = mcpCommand(toolName, payload, env)
  return new Promise((resolve) => {
    const child = spawn(spec.cmd, spec.args, {
      // A group signal must let the launcher return the task id for cancellation.
      detached: toolName === 'delegate_task',
      stdio: [spec.input !== undefined ? 'pipe' : 'ignore', 'pipe', 'pipe'],
      env: spec.env,
    })
    let stdout = '', stderr = '', done = false
    const finish = (res) => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolve(res)
    }
    const timer = setTimeout(() => {
      try { child.kill('SIGTERM') } catch {}
      finish({ ok: false, error: `${toolName} timed out after ${timeout}ms` })
    }, timeout)
    timer.unref()
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', (chunk) => { stdout += chunk })
    child.stderr.on('data', (chunk) => { stderr += chunk })
    child.on('error', (err) => finish({ ok: false, error: err.message }))
    child.on('close', (code) => finish(parseMcpOutput(stdout, stderr, code ?? 1)))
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

function tryParseJson(text) {
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

function findBalancedObjects(text) {
  const candidates = []
  let depth = 0, start = -1, inString = false, escaped = false
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (inString) {
      if (escaped) escaped = false
      else if (ch === '\\') escaped = true
      else if (ch === '"') inString = false
      continue
    }
    if (ch === '"') {
      inString = true
    } else if (ch === '{') {
      if (depth === 0) start = i
      depth++
    } else if (ch === '}') {
      if (depth > 0) {
        depth--
        if (depth === 0 && start >= 0) {
          candidates.push(text.slice(start, i + 1))
          start = -1
        }
      }
    }
  }
  return candidates
}

function extractJson(text, validate = () => true) {
  if (typeof text !== 'string' || !text.trim()) return null
  const trimmed = text.trim()
  const direct = tryParseJson(trimmed)
  if (direct !== null) return validate(direct) ? direct : null
  const fenced = []
  for (const m of trimmed.matchAll(/```(?:json)?\s*\r?\n([\s\S]*?)```/gi)) fenced.push(m[1].trim())
  for (let i = fenced.length - 1; i >= 0; i--) {
    const v = tryParseJson(fenced[i])
    if (v !== null && validate(v)) return v
  }
  const objects = findBalancedObjects(trimmed)
  for (let i = objects.length - 1; i >= 0; i--) {
    const v = tryParseJson(objects[i])
    if (v !== null && validate(v)) return v
  }
  return null
}

function buildTaskPrompt(prompt, schema, { cwd, readOnly } = {}) {
  const header = []
  if (cwd && !readOnly && schema?.properties?.results) {
    header.push(`Verify ${cwd} without changing it. Create, modify and remove only the temporary detached worktree requested below. Use git -C with the appropriate worktree.`)
  } else if (cwd) {
    header.push(`Work ONLY in ${cwd}. Use \`git -C ${JSON.stringify(cwd)}\` for git commands and do not inspect or modify files outside ${cwd}.`)
  }
  if (cwd && (schema?.properties?.results || schema?.properties?.dispositions || schema?.properties?.verdict)) {
    header.push('You may also read the referenced finding reports in the Git directory, even when it is outside this checkout.')
  }
  if (readOnly) {
    header.push('Read-only step: never edit, create, or delete any file, never commit or push, and never start another workflow or delegate.')
  } else {
    header.push('Do not start another workflow or delegate.')
  }
  return `${header.join('\n')}\n\n${prompt}\n\nReturn ONLY a single valid JSON object conforming to this JSON Schema as your final response (no markdown fences and no surrounding prose):\n${JSON.stringify(schema)}`
}

function isTaskDone(status) {
  if (!status || typeof status !== 'object') return false
  if (status.workState === 'result_available') return true
  if (status.hasPendingChildRuns) return false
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

function runTaskSync({ target, prompt, schema, role = 'review', title = 'Agent workflow task', cwd, readOnly = true, timeoutMs = 3 * 3600000, validate, env = process.env, pollMs }) {
  const check = (v) => matchesSchema(v, schema) && (!validate || validate(v))
  const deadline = Date.now() + timeoutMs
  const start = callToolSync('delegate_task', {
    task: buildTaskPrompt(prompt, schema, { cwd, readOnly }),
    target: { providerInstanceId: target.providerInstanceId, model: target.model, options: target.options },
    role,
    title,
    mode: 'async',
    clientRequestId: crypto.randomUUID(),
  }, { env })
  if (!start.ok || !start.data?.taskId) {
    return { ok: false, timedOut: false, status: 'start_failed', error: start.error || 'delegate_task returned no taskId', text: start.error || '' }
  }
  const taskId = start.data.taskId
  const cancel = (reason) => callToolSync('task_cancel', { taskId, reason }, { env, timeout: 10000 })
  const onSig = (sig) => { cancel(`interrupted by ${sig}`); process.exit(sig === 'SIGINT' ? 130 : 143) }
  process.once('SIGINT', onSig)
  process.once('SIGTERM', onSig)
  let polls = 0
  try {
    let cur = start.data
    for (;;) {
      if (cur?.hasPendingQuestion || cur?.pendingApproval) {
        cancel('blocked on interactive prompt')
        return { ok: false, timedOut: false, status: 'blocked', error: 'delegated task blocked on question or approval', text: '', taskId }
      }
      const remaining = deadline - Date.now()
      if (remaining <= 0) {
        cancel('timed out')
        return { ok: false, timedOut: true, status: 'timed_out', error: `timed out after ${Math.round(timeoutMs / 1000)}s`, text: '', taskId }
      }
      if (isTaskDone(cur)) return { ...evaluateCompletedTask(cur, check), taskId }
      const envPoll = Number(env.T3_DELEGATE_POLL_MS)
      const step = pollMs ?? (envPoll > 0 ? envPoll : (polls < 5 ? 2000 : 5000))
      sleepSync(Math.min(step, remaining))
      if (Date.now() >= deadline) continue
      polls++
      const polled = callToolSync('task_status', { taskId }, { env, timeout: Math.max(1, Math.min(30000, deadline - Date.now())) })
      if (Date.now() >= deadline) continue
      if (!polled.ok) {
        cancel('task_status failed')
        return { ok: false, timedOut: false, status: 'status_error', error: polled.error, text: polled.error, taskId }
      }
      cur = polled.data
    }
  } finally {
    process.removeListener('SIGINT', onSig)
    process.removeListener('SIGTERM', onSig)
  }
}

async function runTaskAsync({ target, prompt, schema, role = 'review', title = 'Agent workflow task', cwd, readOnly = true, timeoutMs = 3 * 3600000, validate, env = process.env, pollMs, onCancelRegister }) {
  const check = (v) => matchesSchema(v, schema) && (!validate || validate(v))
  const deadline = Date.now() + timeoutMs
  const starting = callToolAsync('delegate_task', {
    task: buildTaskPrompt(prompt, schema, { cwd, readOnly }),
    target: { providerInstanceId: target.providerInstanceId, model: target.model, options: target.options },
    role,
    title,
    mode: 'async',
    clientRequestId: crypto.randomUUID(),
  }, { env })
  let cancelled = false
  const cancel = async (reason) => {
    if (cancelled) return
    cancelled = true
    // A signal can arrive after T3 accepted the request but before it returned the id.
    const { data } = await starting
    if (data?.taskId) callToolSync('task_cancel', { taskId: data.taskId, reason }, { env, timeout: 10000 })
  }
  const unregister = onCancelRegister?.(cancel)
  let polls = 0
  try {
    const start = await starting
    if (!start.ok || !start.data?.taskId) {
      return { ok: false, timedOut: false, status: 'start_failed', error: start.error || 'delegate_task returned no taskId', text: start.error || '' }
    }
    const taskId = start.data.taskId
    let cur = start.data
    for (;;) {
      if (cancelled) return { ok: false, timedOut: false, status: 'cancelled', error: 'cancelled', text: '', taskId }
      if (cur?.hasPendingQuestion || cur?.pendingApproval) {
        await cancel('blocked on interactive prompt')
        return { ok: false, timedOut: false, status: 'blocked', error: 'delegated task blocked on question or approval', text: '', taskId }
      }
      const remaining = deadline - Date.now()
      if (remaining <= 0) {
        await cancel('timed out')
        return { ok: false, timedOut: true, status: 'timed_out', error: `timed out after ${Math.round(timeoutMs / 1000)}s`, text: '', taskId }
      }
      if (isTaskDone(cur)) return { ...evaluateCompletedTask(cur, check), taskId }
      const envPoll = Number(env.T3_DELEGATE_POLL_MS)
      const step = pollMs ?? (envPoll > 0 ? envPoll : (polls < 5 ? 2000 : 5000))
      await sleepAsync(Math.min(step, remaining))
      if (cancelled) return { ok: false, timedOut: false, status: 'cancelled', error: 'cancelled', text: '', taskId }
      if (Date.now() >= deadline) continue
      polls++
      const polled = await callToolAsync('task_status', { taskId }, { env, timeout: Math.max(1, Math.min(30000, deadline - Date.now())) })
      if (Date.now() >= deadline) continue
      if (!polled.ok) {
        await cancel('task_status failed')
        return { ok: false, timedOut: false, status: 'status_error', error: polled.error, text: polled.error, taskId }
      }
      cur = polled.data
    }
  } finally {
    if (unregister) unregister()
  }
}

module.exports = {
  SOL,
  isAvailable,
  callToolSync,
  callToolAsync,
  resolveTarget,
  matchesSchema,
  extractJson,
  buildTaskPrompt,
  runTaskSync,
  runTaskAsync,
}
