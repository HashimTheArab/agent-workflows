#!/usr/bin/env node
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')
const { once } = require('node:events')

const models = { opus: 'gpt-6.3-astra', sonnet: 'gpt-6.2-sol' }
const workflow = path.join(__dirname, '../plugins/engineering-workflows/workflows/converge-pr.js')
const LIMIT = /usage limit|rate.?limit|too many requests|\b429\b|hit your .*limit/i

function strictSchema(key, value) {
  if (value?.type !== 'object') return value
  return { ...value, additionalProperties: false, required: Object.keys(value.properties) }
}

const activeCleanups = new Set()
for (const sig of ['SIGINT', 'SIGTERM']) {
  process.once(sig, () => {
    for (const cleanup of activeCleanups) cleanup(sig)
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

const host = { reviewer: path.join(__dirname, 'codex-review.js'), deep: models.opus, sh: runShell }

async function main() {
  const args = JSON.parse(fs.readFileSync(0, 'utf8'))
  const source = fs.readFileSync(workflow, 'utf8').replace(/^export const meta =/, 'const meta =')
  const AsyncFunction = (async () => {}).constructor
  const run = new AsyncFunction('args', 'agent', 'parallel', 'phase', 'log', 'codexHost', source)
  const parallel = async (steps) => {
    const settled = await Promise.allSettled(steps.map((step) => Promise.resolve().then(step)))
    return settled.map((r) => (r.status === 'fulfilled' ? r.value : null))
  }
  const common = args.wt ? spawnSync('git', ['-C', args.wt, 'rev-parse', '--path-format=absolute', '--git-common-dir'], { encoding: 'utf8' }) : null
  const wtAbs = args.wt ? path.resolve(args.wt) : ''
  const commonAbs = common?.status === 0 && common.stdout.trim() ? path.resolve(common.stdout.trim()) : ''
  const extraWriteDirs = commonAbs && commonAbs !== wtAbs && !commonAbs.startsWith(`${wtAbs}${path.sep}`) ? ['--add-dir', commonAbs] : []
  const wtState = () => {
    if (!args.wt) return ''
    const h = spawnSync('git', ['-C', args.wt, 'rev-parse', 'HEAD'], { encoding: 'utf8' })
    const s = spawnSync('git', ['-C', args.wt, 'status', '--porcelain'], { encoding: 'utf8' })
    return h.status === 0 && s.status === 0 ? `${h.stdout.trim()}\n${s.stdout}` : null
  }
  const agent = async (prompt, { label, model, effort, schema }) => {
    if (!Object.hasOwn(models, model)) throw new Error(`Unknown model for ${label}: ${model}`)
    const readOnly = Boolean(schema.properties.findings || schema.properties.verdict)
    const sandboxArgs = readOnly ? ['--sandbox', 'read-only'] : ['--sandbox', 'workspace-write', ...extraWriteDirs]
    for (let attempt = 0; attempt < 2; attempt++) {
      const before = readOnly ? null : wtState()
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
        console.error(`${label} (${models[model]}, ${effort})${attempt ? ' [retry]' : ''}`)
        child = spawn('codex', ['exec', '--ephemeral', '-C', args.wt, '-m', models[model],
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
        const untouched = readOnly || (before !== null && wtState() === before)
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
