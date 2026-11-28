export const meta = {
  name: 'converge-pr',
  description: 'Blind size check, then at most 3 review rounds (Codex Sol + Opus) with a fresh fixer, closure checks and arbiters, on one open PR branch',
  whenToUse: 'Take a built PR branch to ready under the delivery-loop rules. args: {wt, base, pr, gate, done, budget: {lines, files?, concepts?}, rules?, notes?, skipSizeCheck?}. The round count lives in the worktree git dir, so a rerun continues it.',
  phases: [
    { title: 'Size check', detail: 'a fresh reviewer sees only the done lines and the diff; one rewrite if the smallest version is 2/3 or less' },
    { title: 'Review', detail: 'round 1 the whole head, round 2 the fixes, round 3 verify only; fresh fixer, closure checks, arbiters' },
  ],
}

const A = args || {}
const { wt: WT, base: BASE, pr: PR, gate: GATE, done: DONE, budget: BUDGET } = A
const RULES = A.rules || 'AGENTS.md'
if (!WT || !BASE || !PR || !GATE || !DONE || !BUDGET?.lines) throw new Error('args.wt, base, pr, gate, done and budget.lines are required')
const DECISIONS = A.notes ? `\nThe owner's fixed decisions (not findings unless one breaks correctness or security; then say which): ${A.notes}` : ''
const MAX_ROUNDS = 3

const str = { type: 'string' }, num = { type: 'number' }, bool = { type: 'boolean' }
const obj = (properties, required = Object.keys(properties)) => ({ type: 'object', properties, required })
const arr = (items) => ({ type: 'array', items })
const FINDING = obj({ severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] }, file: str, line: num, title: str, scenario: str, causedBy: str }, ['severity', 'file', 'title', 'scenario'])
const FINDINGS = obj({ findings: arr(FINDING) })
const CODEX = obj({ complete: bool, findings: arr(FINDING) })
const SH = obj({ exitCode: num, output: str })
const COUNT = obj({ lines: num })
const SIZE = obj({ currentLines: num, smallestLines: num, design: str })
const FIXED = obj({
  outcome: { type: 'string', enum: ['done', 'blocked'] }, reason: str, head: str,
  dispositions: arr(obj({ id: str, action: { type: 'string', enum: ['fixed', 'reverted', 'rejected', 'follow-up'] }, reason: str, test: str }, ['id', 'action', 'reason'])),
}, ['outcome', 'reason', 'head', 'dispositions'])
const VERDICT = obj({ verdict: { type: 'string', enum: ['finding-stands', 'rejection-valid'] }, reason: str })
const CLOSURE = obj({ results: arr(obj({ id: str, closed: bool, reason: str })) })

const brief = (f) => `${f.id} ${f.severity} ${f.file}${f.line ? `:${f.line}` : ''}: ${f.title}`
const opus = (prompt, label, schema, phase) => agent(prompt, { label, model: 'opus', effort: 'high', schema, phase })
const must = (v, what) => { if (v == null) throw new Error(`${what} returned nothing`); return v }

async function sh(label, cmd, phase, full = false) {
  return must(await agent(`You run one step of a scripted workflow. Do exactly this and nothing else; never retry, fix or interpret anything.
Run this command with the Bash tool and a 600000 ms timeout:
${cmd}
Return its exit code and ${full ? 'its complete output, unchanged' : 'the last 6000 characters of its output'}.`, { label, model: 'sonnet', effort: 'low', schema: SH, phase }), label)
}
const gate = async (label, phase) => {
  const r = await sh(label, `cd ${WT} && ${GATE}`, phase)
  if (r.exitCode !== 0) throw new Error(`${label} failed (exit ${r.exitCode}): ${r.output.slice(-1500)}`)
  const c = await sh(`${label} pushed`, `cd ${WT} && test -z "$(git status --porcelain)" && test "$(git rev-parse HEAD)" = "$(git rev-parse @{u})"`, phase)
  if (c.exitCode !== 0) throw new Error(`${label}: the worktree is dirty or HEAD is not pushed`)
}
const headSha = async (phase) => (await sh('head', `git -C ${WT} rev-parse HEAD`, phase)).output.trim().split('\n').pop()
const nonTestLines = async (label, phase) => must(await agent(`Count the added plus removed lines in \`git -C ${WT} diff ${BASE}...HEAD\`, leaving out test files, fixtures, snapshots, lockfiles and generated files. Return only the number.`, { label, model: 'sonnet', effort: 'low', schema: COUNT, phase }), label).lines

// Review state survives reruns and handoffs in the same worktree.
const STATE = `"$(git -C ${WT} rev-parse --absolute-git-dir)/converge-pr.json"`
const loaded = (await sh('load state', `cat ${STATE} 2>/dev/null || echo '{}'`, 'Review', true)).output.trim()
let state
try { state = JSON.parse(loaded.slice(loaded.indexOf('{'))) } catch { throw new Error(`unreadable review state in the worktree git dir; fix or delete converge-pr.json: ${loaded.slice(0, 300)}`) }
if (state.pr !== PR) state = { pr: PR, roundsUsed: 0, reviewedHead: null, verifiedHead: null, sizeChecked: false, sizeHandBack: null, carried: [], fixed: [], rejected: [], followUps: [], history: [] }
// Saved state stays small, so the copy through the shell step is exact.
const cut = (t, n = 300) => (t && t.length > n ? `${t.slice(0, n)}…` : t)
const slim = (f) => ({ id: f.id, severity: f.severity, file: f.file, line: f.line, title: cut(f.title, 160), scenario: cut(f.scenario), causedBy: f.causedBy, mustFix: f.mustFix, before: f.before, test: f.test })
const save = () => {
  const keep = { ...state, carried: state.carried.map(slim), fixed: state.fixed.map(slim), history: state.history.slice(-30).map((h) => cut(h, 400)) }
  return sh('save state', `cat > ${STATE} <<'CONVERGE_PR_STATE'\n${JSON.stringify(keep)}\nCONVERGE_PR_STATE`, 'Review')
}
const finish = async (extra) => {
  await save()
  const { carried, fixed, rejected, followUps, history, roundsUsed, reviewedHead } = state
  return { ready: false, roundsUsed, reviewedHead, open: carried.map(brief), fixed: fixed.map((f) => `${brief(f)} (test: ${f.test})`), rejected, followUps, history, ...extra }
}
if (state.roundsUsed >= MAX_ROUNDS) return finish({ handBack: `all ${MAX_ROUNDS} rounds are used; the owner decides what happens next` })
if (state.sizeHandBack && !A.skipSizeCheck) return finish({ handBack: state.sizeHandBack })

const rules = `You work in the worktree ${WT} (PR ${PR}). Follow ${RULES} and the delivery-loop skill (engineering-workflows). Never force-push, merge or push to the default branch. Commit and push normally. Before returning, run the gate and make it pass: ${GATE}. Return the pushed head SHA.${DECISIONS}`

// ---- Size check: blind to the design and the author's case.
if (!state.sizeChecked && !A.skipSizeCheck) {
  phase('Size check')
  const est = must(await opus(`You are a blind size reviewer in fresh context, read-only: never edit, commit or push. You see only the done lines and the diff; do not read the PR body, issue, commit messages or any design note.
Done lines:\n${DONE}\nBudget: ${JSON.stringify(BUDGET)}
The change is \`git -C ${WT} diff ${BASE}...HEAD\`. If the simplify-diff skill (engineering-workflows) is available, apply it.
currentLines: added plus removed non-test lines in the diff. smallestLines: your estimate for the smallest correct version that meets every done line, in the same units. design: that version, concretely (what to delete, merge or replace). No bug or style findings.`, 'size check', SIZE, 'Size check'), 'size check')
  state.history.push(`Size check: ${est.currentLines} lines, smallest ${est.smallestLines}`)
  log(`size check: ${est.currentLines} lines now, smallest correct about ${est.smallestLines}`)
  let lines = est.currentLines
  if (est.smallestLines <= (est.currentLines * 2) / 3) {
    const rw = must(await opus(`${rules}
A blind size check puts a correct version at about ${est.smallestLines} non-test lines against ${est.currentLines} now. Rewrite the change once to that design, keeping every done line:\n${DONE}\nDesign:\n${est.design}
Keep the tests that check a done line; delete code and tests for behavior no done line needs. Return one disposition with id "size": fixed, or rejected with evidence that the design misses a done line.`, 'size rewrite', FIXED, 'Size check'), 'size rewrite')
    if (rw.outcome !== 'done') throw new Error(`size rewrite blocked: ${rw.reason}`)
    state.sizeChecked = true // one rewrite only, even if a later step fails
    await save()
    await gate('gate after size rewrite', 'Size check')
    lines = await nonTestLines('count after rewrite', 'Size check')
    state.history.push(`Size rewrite: ${rw.dispositions.map((d) => `${d.action}: ${d.reason}`).join('; ')}; now ${lines} lines`)
  }
  state.sizeChecked = true
  if (lines > BUDGET.lines * 1.5) state.sizeHandBack = `${lines} non-test lines against a budget of ${BUDGET.lines} (over 1.5x); rerun with skipSizeCheck once the owner accepts the size`
  await save()
  if (state.sizeHandBack) return finish({ handBack: state.sizeHandBack })
}

// ---- Review: round 1 the whole head, round 2 the fixes, round 3 verify only.
phase('Review')
const codexReview = async (r, base) => {
  const run = await sh(`codex review r${r}`, `cd ${WT} && f="$(git rev-parse --absolute-git-dir)/codex-review-r${r}.md" && git fetch -q origin && codex review --base ${base} -c model="gpt-6.2-sol" -c model_reasoning_effort="high" < /dev/null > "$f" 2>&1; echo "EXIT=$? FILE=$f"`, 'Review')
  const m = run.output.match(/EXIT=(\d+) FILE=(\S+)/)
  if (!m || m[1] !== '0') throw new Error(`codex review r${r} failed: ${run.output.slice(-800)}`)
  const out = must(await agent(`Read ${m[2]}. It is a Codex code review; its final answer starts after the last line that is exactly "codex". complete=false if there is no such final answer or the run ended in an error. Otherwise convert each finding in the final answer verbatim: severity from its [P0]-[P3] tag, file path relative to ${WT}, line, title, and the full explanation as scenario. A final answer with no findings is complete with an empty list. Do not add, drop or judge findings.`, { label: `convert codex r${r}`, model: 'sonnet', effort: 'low', schema: CODEX, phase: 'Review' }), `convert codex r${r}`)
  if (!out.complete) throw new Error(`codex review r${r} produced no final answer; an empty run is not a clean review`)
  return out.findings
}
const deepReview = async (r, base, fixedIds) => must(await opus(`You are a deep reviewer in fresh context, read-only: never edit, commit or push. You did not build this; read the code, not anyone's account of it.
PR ${PR} in ${WT}. Review \`git diff ${base}...HEAD\`${r > 1 ? ` (the fixes since the last round and their effects), reading \`git diff ${BASE}...HEAD\` for context. If a finding is caused by one of these fixes, set causedBy to its id: ${fixedIds.join(', ') || 'none'}` : ''}. Rules: ${RULES}.${DECISIONS}
${state.history.length ? `Earlier rounds:\n${state.history.join('\n')}\nRaise a rejected finding again only with new evidence.` : ''}
A finding needs a realistic trigger (who or what hits it) and a material effect. Severity: P0/P1 a real bug or security gap; P2 a concrete correctness, test or design problem; P3 a nit. An empty list is valid.`, `deep review r${r}`, FINDINGS, 'Review'), `deep review r${r}`).findings
const arbiter = (f, reason) => opus(`You are an independent arbiter in fresh context, read-only: you may run tests, never edit, commit or push.
Worktree ${WT} (PR ${PR}). A reviewer raised: ${JSON.stringify(f)}
The implementer rejected it: ${reason}${DECISIONS}
Check the code yourself. Default "finding-stands"; return "rejection-valid" only if the code shows the rejection is right.`, `arbiter ${f.id}`, VERDICT, 'Review')

// Verify claimed fixes and disputed P0/P1s; whatever is not settled carries to the next round.
async function verify(r, open, by) {
  const claims = open.filter((f) => by.get(f.id).action === 'fixed')
  const disputed = open.filter((f) => by.get(f.id).action === 'rejected' && f.severity <= 'P1')
  const [checked, ...verdicts] = await parallel([
    () => claims.length ? opus(`You check claimed fixes in fresh context, read-only in ${WT}: never edit, commit or push there.
Each claim's "before" is the commit the finding was raised on; its fix is \`git diff <before>...HEAD\`.
Claims: ${JSON.stringify(claims.map((f) => ({ ...f, test: by.get(f.id).test || 'none named' })))}
For each id decide from the code at HEAD whether the finding is resolved, and run its named test on both versions in a throwaway copy (\`git -C ${WT} worktree add --detach <tmp> HEAD\`; run the test; check out the non-test files from "before" and run it again; remove the copy). The old-code run must fail on an assertion about the reported behavior, not on build or setup. A P2 fix must only change, narrow or delete code: closed=false if it adds state, a timer, a flag, a lock or a layer. closed=false (with reason) also if unresolved, the test fails at HEAD, or a test was possible but none fails that way on the old code. One result per id.`, `closure r${r}`, CLOSURE, 'Review') : Promise.resolve({ results: [] }),
    ...disputed.map((f) => () => arbiter(f, by.get(f.id).reason)),
  ])
  const results = new Map(must(checked, `closure r${r}`).results.map((c) => [c.id, c]))
  const carried = []
  for (const f of claims) {
    const c = results.get(f.id)
    if (c && c.closed) state.fixed.push({ ...f, test: by.get(f.id).test || 'none' })
    else carried.push({ ...f, mustFix: true, closure: c ? c.reason : 'closure check skipped it' })
  }
  disputed.forEach((f, i) => {
    const v = must(verdicts[i], `arbiter ${f.id}`)
    if (v.verdict === 'finding-stands') carried.push({ ...f, mustFix: true, arbiter: v.reason })
    else state.rejected.push(`${brief(f)}: ${by.get(f.id).reason} (arbiter agreed: ${v.reason})`)
  })
  return carried
}

while (state.roundsUsed < MAX_ROUNDS) {
  const r = ++state.roundsUsed
  await save()
  const head = await headSha('Review')
  if (r === MAX_ROUNDS) {
    // Round 3 starts no fix cycle: whatever round 2 left open goes back to the owner.
    state.history.push(`Round 3 (verify only): ${state.carried.map(brief).join('; ') || 'nothing open'}`)
    if (head !== state.verifiedHead) return finish({ handBack: `HEAD ${head} is not the head verified after round 2 (${state.verifiedHead}); the owner decides` })
    break
  }
  const base = r === 1 ? BASE : state.reviewedHead
  const fixedIds = state.fixed.map((f) => f.id)
  const [cx, dp] = await parallel([() => codexReview(r, base).catch((e) => ({ error: String(e.message || e) })), () => deepReview(r, base, fixedIds)])
  if (cx && cx.error) throw new Error(cx.error)
  const found = [
    ...state.carried,
    ...must(cx, `codex r${r}`).map((f, i) => ({ ...f, id: `C${r}.${i + 1}`, before: head })),
    ...must(dp, `deep r${r}`).map((f, i) => ({ ...f, id: `D${r}.${i + 1}`, before: head })),
  ]
  state.reviewedHead = head
  const open = found.filter((f) => f.mustFix || f.severity !== 'P3')
  state.followUps.push(...found.filter((f) => !open.includes(f)).map(brief))
  state.history.push(`Round ${r}: ${found.map(brief).join('; ') || 'no findings'}`)
  log(`round ${r}: ${open.length} to settle of ${found.length}`)
  state.carried = open
  if (!open.length) { state.verifiedHead = head; break }

  const fx = must(await opus(`${rules}
Review round ${r} left these findings:
${JSON.stringify(open, null, 1)}
For each id, verify it against the code yourself, then pick one action:
- fixed: real; fix it in scope with a test that fails on the old code (revert the fix, see the test fail, restore it). A P2 fix may only change, narrow or delete code.
- follow-up: a real P2 whose fix would add state, a timer, a flag, a lock or a layer. Do not build it.
- reverted: the finding has causedBy set. Revert that earlier fix instead of patching it, and say what the original finding needs now.
- rejected: not real; give concrete evidence.
${open.some((f) => f.mustFix) ? `${open.filter((f) => f.mustFix).map((f) => f.id).join(', ')} were upheld by an arbiter or failed a closure check: fix them or mark them follow-up only if they are P2.\n` : ''}Accepting or rejecting everything are both red flags. Return exactly one disposition per id.`, `fixer r${r}`, FIXED, 'Review'), `fixer r${r}`)
  if (fx.outcome !== 'done') return finish({ handBack: `fixer r${r} blocked: ${fx.reason}` })
  const by = new Map(fx.dispositions.map((d) => [d.id, d]))
  const missed = open.filter((f) => !by.has(f.id))
  if (missed.length) return finish({ handBack: `fixer r${r} skipped ${missed.map((f) => f.id).join(', ')}` })
  await gate(`gate r${r}`, 'Review')

  const reopened = []
  for (const f of open) {
    const d = by.get(f.id)
    const orig = d.action === 'reverted' && state.fixed.find((x) => x.id === f.causedBy)
    // A P0/P1 is fixed or handed back, never parked; a revert must name a fix this run made.
    if ((d.action === 'follow-up' && f.severity <= 'P1') || (d.action === 'reverted' && !orig)) {
      reopened.push({ ...f, mustFix: true, scenario: `${f.scenario} [fixer said ${d.action}: ${d.reason}]` })
      continue
    }
    if (d.action === 'follow-up') state.followUps.push(`${brief(f)}: ${d.reason}`)
    if (d.action === 'rejected' && f.severity > 'P1') state.rejected.push(`${brief(f)}: ${d.reason}`)
    if (d.action !== 'reverted') continue
    // A fix that caused a new finding is reverted; its original finding is open again.
    state.fixed = state.fixed.filter((x) => x !== orig)
    state.history.push(`${f.id} reverted ${f.causedBy}: ${d.reason}`)
    if (orig.severity <= 'P1') reopened.push({ ...orig, mustFix: true, scenario: `${orig.scenario} [fix reverted: ${d.reason}]` })
    else state.followUps.push(`${brief(orig)}: fix reverted, ${d.reason}`)
  }
  state.carried = [...(await verify(r, open, by)), ...reopened]
  state.verifiedHead = await headSha('Review')
  state.history.push(`Round ${r} settled: carried ${state.carried.map((f) => f.id).join(', ') || 'none'}`)
  await save()
}

return finish({ ready: state.carried.length === 0 })
