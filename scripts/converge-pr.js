#!/usr/bin/env node
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawn } = require('node:child_process')
const { once } = require('node:events')

const models = { opus: 'gpt-6.3-astra', sonnet: 'gpt-6.2-sol' }
const workflow = path.join(__dirname, '../plugins/engineering-workflows/workflows/converge-pr.js')
const host = { reviewer: path.join(__dirname, 'codex-review.js'), deep: models.opus }

function strictSchema(key, value) {
  if (value?.type !== 'object') return value
  return { ...value, additionalProperties: false, required: Object.keys(value.properties) }
}

async function main() {
  const args = JSON.parse(fs.readFileSync(0, 'utf8'))
  const source = fs.readFileSync(workflow, 'utf8').replace(/^export const meta =/, 'const meta =')
  const AsyncFunction = (async () => {}).constructor
  const run = new AsyncFunction('args', 'agent', 'parallel', 'phase', 'log', 'codexHost', source)
  const parallel = (steps) => Promise.all(steps.map(step => step()))
  const agent = async (prompt, { label, model, effort, schema }) => {
    if (!Object.hasOwn(models, model)) throw new Error(`Unknown model for ${label}`)
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'converge-'))
    try {
      const spec = path.join(dir, 'schema.json'), out = path.join(dir, 'answer.json')
      fs.writeFileSync(spec, JSON.stringify(schema, strictSchema))
      const readOnly = schema.properties.findings || schema.properties.smallestLines
      console.error(`${label} (${models[model]}, ${effort})`)
      const child = spawn('codex', ['exec', '--ephemeral', '-C', args.wt, '-m', models[model],
        '-c', `model_reasoning_effort="${effort}"`, ...(readOnly ? ['--sandbox', 'read-only'] : []),
        '--output-schema', spec, '-o', out, '-'], { stdio: ['pipe', 'ignore', 'inherit'], timeout: 3 * 3600000 })
      child.stdin.on('error', () => child.kill())
      child.stdin.end(`You are one step inside converge-pr. Do not start another workflow or delegate. Use 0 for an unknown line and "" for inapplicable text fields.\n${prompt}`)
      const [code, signal] = await once(child, 'close')
      if (code !== 0) throw new Error(`${label} failed (${signal || code})`)
      return JSON.parse(fs.readFileSync(out, 'utf8'))
    } catch (error) {
      throw new Error(`${label} returned no usable result\n${error.message}`)
    } finally {
      fs.rmSync(dir, { recursive: true, force: true })
    }
  }
  const result = await run(args, agent, parallel, console.error, console.error, host)
  if (result.handBack?.startsWith('failed: fetch base failed')) {
    console.error('Check standalone codex exec access to Git, the network and gh. Parent session grants do not carry over.')
  }
  console.log(JSON.stringify(result))
  if (!result.ready) process.exitCode = 1
}

main().catch(error => {
  console.error(error.message)
  process.exitCode = 2
})
