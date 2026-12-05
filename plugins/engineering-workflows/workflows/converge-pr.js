export const meta = {
  name: 'converge-pr',
  description: 'Blind size check, then at most 3 review rounds (Codex Sol + Opus) with a fresh fixer, closure checks and arbiters, on one open PR branch; one round for a small low-risk change',
  whenToUse: 'Take a built PR branch to ready under the delivery-loop rules. args: {wt, base, pr, gate, done, budget: {lines, files?, concepts?}, rules?, notes? (builder context, not decisions), roundsUsed?, skipSizeCheck?, replyBots? (true only where the repo rules allow PR replies)}. Every ending after the start-up checks writes a Review section (size check, rounds, fixed, remaining, not counted, bots, rounds used, clean head) into the PR body between converge-pr:review markers and returns it as review; a failed write hands back, and the caller saves review in the body. A rerun continues the rounds the body or roundsUsed arg records (3 in all, fixes through round 2), carries the findings it left open, and reviews only what changed since the clean head; a PR with all 3 used and no clean head, or a failed start-up (fetch, jq), is handed back with the body untouched, so a saved count is never overwritten.',
  phases: [
    { title: 'Size check', detail: 'a small low-risk change skips it; else a fresh reviewer sees only the done lines and the diff; one rewrite if the smallest version is 2/3 or less' },
    { title: 'Review', detail: 'round 1 the whole head (on a rerun, the changes since the clean head), round 2 the fixes, round 3 verify only; fresh fixer, closure checks, arbiters' },
    { title: 'Bots', detail: 'wait for the review bots on the final head; fix (P2 only), reject or list each open bot thread, and hand back a P0/P1; reply and resolve it when replyBots is set' },
  ],
}

const A = args || {}
const { wt: WT, base: BASE, pr: PR, gate: GATE, done: DONE, budget: BUDGET } = A
const RULES = A.rules || 'AGENTS.md'
const q = (s) => `'${String(s).replace(/'/g, `'\\''`)}'` // shell-quote
const WTQ = q(WT)
if (!WT || !BASE || !PR || !GATE || !DONE || !BUDGET?.lines) throw new Error('args.wt, base, pr, gate, done and budget.lines are required')
// Only the owner's quoted words settle a decision; builder notes stay open to challenge.
const NOTES = A.notes ? `\nBuilder's notes (context, not decisions; check them like any other claim, and treat one as the owner's decision only where it quotes the owner): ${A.notes}` : ''
const MAX_ROUNDS = 3, SMALL_LINES = 50
// The round count belongs to the PR: a rerun continues it and never lowers it.
const USED = A.roundsUsed || 0
const START = '<!-- converge-pr:review:start -->', END = '<!-- converge-pr:review:end -->'

const str = { type: 'string' }, num = { type: 'number' }, bool = { type: 'boolean' }
const obj = (properties, required = Object.keys(properties)) => ({ type: 'object', properties, required })
const arr = (items) => ({ type: 'array', items })
const FINDING = obj({ severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] }, file: str, line: num, title: str, scenario: str, causedBy: str }, ['severity', 'file', 'title', 'scenario'])
const FINDINGS = obj({ findings: arr(FINDING) })
const CODEX = obj({ complete: bool, findings: arr(FINDING) })
const SH = obj({ exitCode: num, output: str })
const PATHS = obj({ paths: arr(str) })
const SIZE = obj({ smallestLines: num, design: str, elsewhere: bool, where: str, elsewhereLines: num })
const RISK = obj({ risky: bool, reason: str })
const FIXED = obj({
  outcome: { type: 'string', enum: ['done', 'blocked'] }, reason: str,
  dispositions: arr(obj({ id: str, action: { type: 'string', enum: ['fixed', 'reverted', 'rejected', 'follow-up'] }, reason: str, test: str, causedBy: str }, ['id', 'action', 'reason'])),
}, ['outcome', 'reason', 'dispositions'])
const VERDICT = obj({ verdict: { type: 'string', enum: ['finding-stands', 'rejection-valid'] }, reason: str })
const CLOSURE = obj({ results: arr(obj({ id: str, closed: bool, reason: str })) })

const brief = (f) => `${f.id} ${f.severity} ${f.file}${f.line ? `:${f.line}` : ''}: ${f.title}`
const opus = (prompt, label, schema, phase) => agent(prompt, { label, model: 'opus', effort: 'high', schema, phase })
const oneLine = (s) => String(s || '').replace(/\s+/g, ' ').trim()
const bullets = (xs, none = 'None.') => xs.map((x) => `- ${x}`).join('\n') || none
const must = (v, what) => { if (v == null) throw new Error(`${what} returned nothing`); return v }

async function sh(label, cmd, phase) {
  return must(await agent(`You run one step of a scripted workflow. Do exactly this and nothing else; never retry, fix or interpret anything.
Run this command with the Bash tool and a 600000 ms timeout:
${cmd}
Return its exit code and the last 6000 characters of its output.`, { label, model: 'sonnet', effort: 'low', schema: SH, phase }), label)
}
let gatedHead = null // readiness holds only for the commit the last gate passed on
const gate = async (label, phase) => {
  // The step prints only the log path and exit code, so the runner has nothing to summarise; the tail is read on failure.
  const r = await sh(label, `cd ${WTQ} && f="$(git rev-parse --absolute-git-dir)/converge-${label.replace(/\W+/g, '-')}.log" && ( ${GATE}
) > "$f" 2>&1; c=$?; echo "LOG=$f"; echo "EXIT=$c"`, phase)
  // The step agent may reorder the two lines or add text around them; a second, different exit code fails closed.
  // The log path only matters for a failed gate's diagnostics.
  const one = re => { const v = new Set([...r.output.matchAll(re)].map(x => x[1])); return v.size === 1 ? [...v][0] : undefined }
  const m = [, one(/^LOG=(.+?)\s*$/gm), one(/^EXIT=(\d+)\s*$/gm)]
  if (!m[2]) throw new Error(`${label}: no single exit code seen\n${r.output.slice(-800)}`)
  if (m[2] !== '0') {
    const t = await sh(`${label} log`, `tail -c 3000 ${q(m[1])}`, phase)
    throw new Error(`${label} failed (exit ${m[2]})\nlog ${m[1]}:\n${t.output.slice(-1500)}`)
  }
  const c = await sh(`${label} pushed`, `cd ${WTQ} && test -z "$(git status --porcelain)" && test "$(git rev-parse HEAD)" = "$(git rev-parse @{u})" && git rev-parse HEAD`, phase)
  if (c.exitCode !== 0) throw new Error(`${label}: the worktree is dirty or HEAD is not pushed`)
  gatedHead = c.output.trim().split('\n').pop()
}
const headSha = async (phase) => (await sh('head', `git -C ${WTQ} rev-parse HEAD`, phase)).output.trim().split('\n').pop()
// An agent only names the excluded paths (both sides of a rename); git and awk do the count, so a moved file counts only its edits.
const nonTestLines = async (label, phase) => {
  const skip = must(await agent(`Run \`git -C ${WTQ} -c core.quotePath=false diff --no-renames --name-only ${BASE}...HEAD\`. Return the printed paths that are test files, fixtures, snapshots, lockfiles or generated files, exactly as printed, and nothing else.`, { label: `${label}: exclusions`, model: 'sonnet', effort: 'low', schema: PATHS, phase }), label).paths
  const run = await sh(label, `set -o pipefail; cd ${WTQ} && git -c core.quotePath=false diff --numstat ${BASE}...HEAD -- . ${skip.map((p) => q(`:(exclude,literal)${p}`)).join(' ')} | awk -F'\\t' '$1 != "-" { s += $1 + $2 } END { print s + 0 }'`, phase)
  const lines = Number(run.output.trim().split('\n').pop())
  if (run.exitCode !== 0 || !Number.isFinite(lines)) throw new Error(`${label} failed\n${run.output.slice(-800)}`)
  return lines
}

let roundsUsed = 0, reviewedHead = null, carried = [], clean = null // clean: the head an earlier run recorded clean
const fixed = [], rejected = [], followUps = [], history = [], bots = []
// Only a hand-back's first line is published: failures put raw command output after it.
const section = (r) => `${START}
### Review

${history.map((l) => `${oneLine(l)}.`).join('\n')}
Rounds used: ${r.roundsUsed} of ${MAX_ROUNDS}. ${r.ready ? 'Ready.' : `Handed back: ${oneLine(r.handBack.split('\n')[0])}`}
Clean head: ${r.ready ? r.reviewedHead : clean || 'none yet'}

**Fixed:**
${bullets(r.fixed)}

**Remaining, not fixed here:**
${bullets(r.open.map(brief))}

**Not counted (follow-ups, nits, rejections):**
${bullets([...followUps, ...rejected])}

**Bots:**
${bullets(bots)}
${END}`
// Replaces the marked section of the PR body, or appends it once; a failed write is reported, never thrown.
async function writeBody(text) {
  const cmd = `set -o pipefail; cd ${WTQ} && g="$(git rev-parse --absolute-git-dir)" && s="$g/converge-review.md" && o="$g/converge-body.md" && printf '%s\\n' ${q(text)} > "$s" && gh pr view ${q(PR)} --json body -q .body | tr -d '\\r' > "$o" && if grep -qx '${START}' "$o" && grep -qx '${END}' "$o"; then awk -v s="$s" '$0 == "${START}" { while ((getline l < s) > 0) print l; skip = 1; next } $0 == "${END}" { skip = 0; next } !skip' "$o"; else cat "$o"; printf '\\n'; cat "$s"; fi > "$o.new" && gh pr edit ${q(PR)} --body-file "$o.new" > /dev/null && echo WROTE`
  try { const w = await sh('write PR body', cmd, 'Bots'); return w.exitCode === 0 && /WROTE/.test(w.output) } catch { return false }
}
const result = async (extra) => {
  const r = { ready: false, roundsUsed, reviewedHead, open: carried.map(({ id, severity, file, line, title, scenario }) => ({ id, severity, file, line, title, scenario })), fixed: fixed.map((f) => `${brief(f)} (test: ${f.test})`), rejected, followUps, history, bots, ...extra }
  r.review = section(r)
  r.bodyWritten = await writeBody(r.review)
  // Without the saved count a later run would start the rounds over.
  if (!r.bodyWritten) Object.assign(r, { ready: false, handBack: `the PR body was not updated; save the returned review in it before any rerun${r.handBack ? `. ${r.handBack}` : ''}` })
  return r
}
// Fetch once so the size check and both reviewers compare against the same base.
// The bot phase needs jq; a missing one must fail before any round is used.
// It also reads the rounds, clean head and open findings an earlier run recorded in the PR body; the highest count anywhere wins, so a stray or legacy line cannot lower it.
// A clean head no fetch can reach is dropped, so the head is reviewed whole. Counts print last: the step keeps only the output's tail.
// A failure here returns before the body is written, so it cannot overwrite a saved count.
const fetched = await sh('fetch base', `command -v jq > /dev/null || { echo 'jq is not installed'; exit 1; }; git -C ${WTQ} fetch -q origin && b="$(cd ${WTQ} && gh pr view ${q(PR)} --json body -q .body)" && b="\${b//$'\\r'/}" && o="$(sed -n '/^\\*\\*Remaining, not fixed here:\\*\\*$/,/^$/s/^- //p' <<<"$b")" && c="$(sed -n 's/^Clean head: \\([0-9a-f]\\{40\\}\\)$/\\1/p' <<<"$b" | tail -1)" && { [ -z "$c" ] || git -C ${WTQ} cat-file -e "$c^{commit}" 2> /dev/null || git -C ${WTQ} fetch -q origin "$c" 2> /dev/null || c=''; } && { [ -z "$o" ] || sed 's/^/OPEN=/' <<<"$o"; } && echo "OPENS=$(grep -c . <<<"$o")" && echo "USED=$(sed -n 's/^Rounds used: \\([0-9]*\\) of .*/\\1/p' <<<"$b" | sort -n | tail -1)" && echo "CLEAN=$c"`, 'Review').catch((e) => ({ exitCode: 1, output: String(e.message || e) }))
// Findings an earlier run handed back stay open until a fix or the code shows them closed; the body keeps only their titles.
const prior = [...fetched.output.matchAll(/^OPEN=(\S+) (P[0-3]) (.+?)(?::(\d+))?: (.*?)\s*$/gm)].map((m, i) => ({
  id: `R${i + 1}`, severity: m[2], file: m[3], ...(m[4] ? { line: Number(m[4]) } : {}), title: m[5], mustFix: m[2] <= 'P1',
  scenario: `handed back open by an earlier run as ${m[1]}; the PR body keeps only its title`,
}))
if (fetched.exitCode !== 0 || prior.length !== Number(fetched.output.match(/OPENS=(\d+)/)?.[1])) return { ready: false, roundsUsed: 0, handBack: `failed: fetch base failed\n${fetched.output.slice(-800)}` }
roundsUsed = Math.max(USED, Number(fetched.output.match(/USED=(\d+)/)?.[1] || 0))
carried = prior
if (roundsUsed > 0) clean = fetched.output.match(/CLEAN=([0-9a-f]{40})/)?.[1] || null
// The earlier run's section stays as written.
if (roundsUsed >= MAX_ROUNDS && !clean) return { ready: false, roundsUsed, handBack: `this PR already used ${roundsUsed} review round(s) and has no clean head; the owner decides what runs next` }

try {
  const rules = `You work in the worktree ${WT} (PR ${PR}). Follow ${RULES} and the delivery-loop skill (engineering-workflows). Never force-push, merge or push to the default branch. Commit and push normally. Before returning, run the gate and make it pass: ${GATE}.${NOTES}`

  // ---- A rerun reviews only delta: HEAD's tree on top of the clean head plainly merged with the newest commit HEAD
  // has merged in that is on both the base and the default branch, as the Review record check counts merges.
  // A conflicted merge gets the whole head reviewed (full): the conflicted tree hides some resolutions.
  let delta = null, deltaHead = null, small = false, before = 0
  if (clean) {
    const ct = 'git -c user.name=converge-pr -c user.email=converge-pr@localhost commit-tree'
    const d = await sh('changes since clean head', `cd ${WTQ} && h="$(git rev-parse HEAD)" && db="$(gh repo view --json defaultBranchRef -q .defaultBranchRef.name)" && mb="$(git merge-base --octopus "$h" ${q(BASE)} "origin/$db")" && { t="$(git merge-tree --write-tree ${clean} "$mb")"; c=$?; [ $c -le 1 ]; } && t="$(head -1 <<<"$t")" && echo "HEAD=$h" && if [ $c = 1 ]; then echo DELTA=full; elif [ "$t" = "$(git rev-parse "$h^{tree}")" ]; then echo DELTA=none; else p="$(${ct} "$t" -p ${clean} -p "$mb" -m 'clean head with plain merges of the base')" && echo "DELTA=$(${ct} "$h^{tree}" -p "$p" -m 'changes since the clean head')"; fi`, 'Review')
    delta = d.output.match(/^DELTA=(none|full|[0-9a-f]{40})\s*$/m)?.[1]
    deltaHead = d.output.match(/^HEAD=([0-9a-f]{40})\s*$/m)?.[1]
    if (d.exitCode !== 0 || !delta || !deltaHead) throw new Error(`changes since clean head ${clean} failed\n${d.output.slice(-800)}`)
    history.push(`Rerun after ${roundsUsed} round(s); clean head ${clean.slice(0, 12)}${delta === 'full' ? `; a merge with ${BASE} resolved conflicts, so the whole head is reviewed` : ''}`)
    if (delta === 'full') delta = null
  } else if (!roundsUsed) {
    // ---- Small and low-risk: no size check and one review round; the PR body records why.
    phase('Size check')
    before = await nonTestLines('count lines', 'Size check')
    const risk = before <= SMALL_LINES ? must(await opus(`You judge one diff in fresh context, read-only: never edit, commit or push. The change is \`git -C ${WTQ} diff ${BASE}...HEAD\`.
risky=true if it changes state, concurrency, persistence, a protocol, security or a public contract (an API, schema, CLI, config key or file format others rely on), adds a heavy runtime dependency, copies or re-derives data another component already serves, or if you are unsure; reason: which, in a few words. Otherwise risky=false and reason "none". No other findings.`, 'risk check', RISK, 'Size check'), 'risk check') : { risky: true, reason: `over ${SMALL_LINES}` }
    small = !risk.risky
    history.push(small ? `Small change: ${before} non-test lines, low risk (${risk.reason}); size check skipped, one review round` : `Not small: ${before} non-test lines, ${risk.reason}`)
  }

  // ---- Size check: blind to the design and the author's case. Runs once, before round 1.
  if (!A.skipSizeCheck && !small && !roundsUsed) {
    const est = must(await opus(`You are a blind size reviewer in fresh context, read-only: never edit, commit or push. You see only the done lines and the diff; do not read the PR body, issue, commit messages or any design note.
Done lines:\n${DONE}\nBudget: ${JSON.stringify(BUDGET)}
The change is \`git -C ${WTQ} diff ${BASE}...HEAD\` (${before} non-test lines). If the simplify-diff skill (engineering-workflows) is available, apply it.
First check placement: does another component in the workspace (another repo, service or API) already own or serve the data this change needs, so the done lines could be met there with much less? If so, elsewhere=true, where: that component and the change there, elsewhereLines: its size in the same units; otherwise elsewhere=false, where empty and elsewhereLines 0.
smallestLines: your estimate for the smallest correct version that meets every done line here, in added plus removed non-test lines. design: that version, concretely (what to delete, merge or replace). No bug or style findings.`, 'size check', SIZE, 'Size check'), 'size check')
    history.push(`Size check: ${before} lines, smallest ${est.smallestLines}${est.elsewhere ? `; elsewhere about ${est.elsewhereLines}: ${est.where}` : ''}`)
    // A much smaller home in another component is a placement decision for whoever owns the PR, not a rewrite here.
    if (est.elsewhere && est.elsewhereLines <= (before * 2) / 3) return result({ handBack: `belongs elsewhere (about ${est.elsewhereLines} lines against ${before}): ${est.where}` })
    log(`size check: ${before} lines now, smallest correct about ${est.smallestLines}`)
    let lines = before
    if (est.smallestLines <= (before * 2) / 3) {
      const rw = must(await opus(`${rules}
A blind size check puts a correct version at about ${est.smallestLines} non-test lines against ${before} now. Rewrite the change once to that design, keeping every done line:\n${DONE}\nDesign:\n${est.design}
The size reviewer saw only these done lines. Read the PR body (\`cd ${WTQ} && gh pr view ${PR}\`) and also keep everything its done lines or any list of required items name.
Keep the tests that check what you keep; delete code and tests for behavior nothing above needs. Return one disposition with id "size": fixed, or rejected with evidence naming the done line or required item the design drops.`, 'size rewrite', FIXED, 'Size check'), 'size rewrite')
      if (rw.outcome !== 'done') return result({ handBack: `size rewrite blocked: ${rw.reason}` })
      await gate('gate after size rewrite', 'Size check')
      lines = await nonTestLines('count after rewrite', 'Size check')
      history.push(`Size rewrite: ${rw.dispositions.map((d) => `${d.action}: ${d.reason}`).join('; ')}; now ${lines} lines`)
    }
    // Over budget with no smaller correct version means the budget was low, not that the owner must decide.
    if (lines > BUDGET.lines) history.push(`Over budget before review: ${lines} lines against ${BUDGET.lines} (smallest correct about ${est.smallestLines})`)
  } else if (!small && !roundsUsed) history.push('Size check: skipped')

  // ---- Review: round 1 the whole head, round 2 the fixes, round 3 verify only.
  phase('Review')
  const reviewFrom = history.length // the deep reviewer sees review rounds only, not the size check
  const codexReview = async (r, target) => {
    const run = await sh(`codex review r${r}`, `cd ${WTQ} && f="$(git rev-parse --absolute-git-dir)/codex-review-r${r}.md" && codex review ${target} -c model="gpt-6.2-sol" -c review_model="gpt-6.2-sol" -c model_reasoning_effort="high" < /dev/null > "$f" 2>&1; echo "EXIT=$?"; echo "FILE=$f"`, 'Review')
    const m = run.output.match(/EXIT=(\d+)\s+FILE=(.+)/)
    if (!m || m[1] !== '0') throw new Error(`codex review r${r} failed\n${run.output.slice(-800)}`)
    const out = must(await agent(`Read the file ${m[2].trim()}. It is a Codex code review; its final answer starts after the last line that is exactly "codex". complete=false if there is no such final answer or the run ended in an error. Otherwise convert each finding in the final answer verbatim: severity from its [P0]-[P3] tag, file path relative to ${WT}, line, title, and the full explanation as scenario. A final answer with no findings is complete with an empty list. Do not add, drop or judge findings.`, { label: `convert codex r${r}`, model: 'sonnet', effort: 'low', schema: CODEX, phase: 'Review' }), `convert codex r${r}`)
    if (!out.complete) throw new Error(`codex review r${r} produced no final answer; an empty run is not a clean review`)
    return out.findings
  }
  // Bare on purpose: no rules, focus list or builder narrative. A rerun's first round adds what its diff is; later rounds add only the review history, fix ids and rejections.
  const deepReview = async (r, range) => must(await opus(`Review PR ${PR} in ${WT}: \`git diff ${range}\`. Read-only: never edit, commit or push.${!reviewedHead && delta ? `
That diff is what changed since an earlier review found ${clean} clean, leaving out plain merges of commits on ${BASE} and the default branch; read \`git diff ${BASE}...HEAD\` for context.` : ''}${reviewedHead ? `
That diff is the fixes since the last round; read \`git diff ${BASE}...HEAD\` for context. If a finding is caused by one of these fixes, set causedBy to its id: ${fixed.map((f) => f.id).join(', ') || 'none'}
Earlier rounds:\n${history.slice(reviewFrom).join('\n')}\nRejected so far, with the reason:\n${rejected.join('\n') || 'none'}\nRaise a rejected finding again only with new evidence.` : ''}
A finding needs a realistic trigger (who or what hits it) and a material effect. A problem the base already has counts only if this diff copies it or newly reaches it; otherwise report it as P3 titled "Pre-existing: ...". Severity: P0/P1 a real bug or security gap; P2 a concrete correctness, test or design problem; P3 a nit. An empty list is valid.`, `deep review r${r}`, FINDINGS, 'Review'), `deep review r${r}`).findings
  const arbiter = (f, reason, phase = 'Review') => opus(`You are an independent arbiter in fresh context, read-only: you may run tests, never edit, commit or push.
Worktree ${WT} (PR ${PR}). A reviewer raised: ${JSON.stringify(f)}
The implementer rejected it: ${reason}${NOTES}
Check the code yourself. Default "finding-stands"; return "rejection-valid" only if the code shows the rejection is right.`, `arbiter ${f.id}`, VERDICT, phase)

  // One fixer per batch; closure checks and arbiters judge what it did.
  async function fixer(label, intro, open, phase) {
    const fx = must(await opus(`${rules}
${intro}
${JSON.stringify(open, null, 1)}
For each id, verify it against the code yourself, then pick one action:
- fixed: real; fix it in scope with a test that fails on the old code (revert the fix, see the test fail, restore it). A P2 fix may only change, narrow or delete code.
- follow-up: a real P2 whose fix would add state, a timer, a flag, a lock or a layer. Do not build it. Never for P0/P1.
- reverted: the finding is caused by one of this run's earlier fixes (${fixed.map((f) => f.id).join(', ') || 'none yet'}; a reviewer may have set causedBy). Set causedBy to that fix's id and revert it instead of patching it.
- rejected: not real; give concrete evidence.
Accepting or rejecting everything are both red flags. Return exactly one disposition per id.`, label, FIXED, phase), label)
    if (fx.outcome !== 'done') return { handBack: `${label} blocked: ${fx.reason}` }
    const by = new Map(fx.dispositions.map((d) => [d.id, d]))
    const missed = open.filter((f) => !by.has(f.id))
    return missed.length ? { handBack: `${label} skipped ${missed.map((f) => f.id).join(', ')}` } : { by }
  }

  // Returns the findings a disposition reopens.
  function triage(open, by) {
    const reopened = [], start = [...fixed] // several findings may name the same fix
    for (const f of open) {
      const d = by.get(f.id)
      const cause = d.causedBy || f.causedBy
      const orig = d.action === 'reverted' && start.find((x) => x.id === cause)
      // A P0/P1 or a failed fix is fixed or handed back, never parked; a revert must name a fix this run made.
      if ((d.action === 'follow-up' && (f.severity <= 'P1' || f.mustFix)) || (d.action === 'reverted' && !orig)) {
        reopened.push({ ...f, mustFix: true, scenario: `${f.scenario} [fixer said ${d.action}: ${d.reason}]` })
        by.set(f.id, { ...d, action: 'parked' })
        continue
      }
      if (d.action === 'follow-up') followUps.push(`${brief(f)}: ${d.reason}`)
      if (d.action === 'rejected' && f.severity > 'P1' && !f.mustFix) rejected.push(`${brief(f)}: ${d.reason}`)
      if (d.action !== 'reverted') continue
      // A fix that caused a new finding is reverted; its original finding is open again.
      history.push(`${f.id} reverted ${cause}: ${d.reason}`)
      if (!fixed.includes(orig)) continue
      fixed.splice(fixed.indexOf(orig), 1)
      if (orig.severity <= 'P1') reopened.push({ ...orig, mustFix: true, scenario: `${orig.scenario} [fix reverted: ${d.reason}]` })
      else followUps.push(`${brief(orig)}: fix reverted, ${d.reason}`)
    }
    return reopened
  }

  // Verify fixes and reverts, and arbitrate disputed P0/P1s and must-fix findings; the rest carries over.
  // Checks the commit the last gate passed on. stale: findings with no fix claimed that round 3 still judges, since no round follows it.
  async function verify(r, open, by, stale, phase = 'Review') {
    const claims = open.filter((f) => ['fixed', 'reverted'].includes(by.get(f.id).action))
    const disputed = open.filter((f) => by.get(f.id).action === 'rejected' && (f.severity <= 'P1' || f.mustFix))
    const [checked, ...verdicts] = await parallel([
      () => claims.length || stale.length ? opus(`You check claimed fixes in fresh context, read-only in ${WT}: never edit, commit or push there.
Each claim's "before" is the commit the finding was raised on; its change is \`git diff <before>...${gatedHead}\`.
Claims: ${JSON.stringify(claims.map((f) => ({ ...f, action: by.get(f.id).action, causedBy: by.get(f.id).causedBy || f.causedBy, test: by.get(f.id).test || 'none named' })))}
For each id decide from the code at ${gatedHead} whether the finding is resolved. For "reverted", check the earlier fix named in causedBy is fully undone and the finding is gone. For "fixed", run its named test on both versions in a throwaway copy (\`git -C ${WTQ} worktree add --detach <tmp> ${gatedHead}\`; run the test; check out the non-test files from "before" and run it again; remove the copy); the old-code run must fail on an assertion about the reported behavior, not on build or setup. A P2 fix must only change, narrow or delete code: closed=false if it adds state, a timer, a flag, a lock or a layer. closed=false (with reason) also if unresolved, the test fails at ${gatedHead}, or a test was possible but none fails that way on the old code. Also read the lines each fix or revert changed: closed=false if they add a new P0/P1 bug (a realistic trigger and a material effect), with that bug as the reason; judge nothing else beyond the claim.${stale.length ? `
No fix is claimed for these: ${JSON.stringify(stale)}
For each, closed=true only when the code it targets no longer exists at ${gatedHead} or no longer behaves as described; the reason must cite the evidence (file:line there, or the commit that removed the code). If its scenario records a failed closure, the fix that failed it must also be gone. Otherwise closed=false.` : ''} One result per id.`, `closure r${r}`, CLOSURE, phase) : Promise.resolve({ results: [] }),
      ...disputed.map((f) => () => arbiter(f, by.get(f.id).reason, phase)),
    ])
    const results = new Map(must(checked, `closure r${r}`).results.map((c) => [c.id, c]))
    const left = []
    for (const f of claims) {
      const c = results.get(f.id)
      if (!c || !c.closed) left.push({ ...f, mustFix: true, scenario: `${f.scenario} [closure: ${c ? c.reason : 'not checked'}]` })
      else if (by.get(f.id).action === 'fixed') fixed.push({ ...f, test: by.get(f.id).test || 'none' })
    }
    for (const f of stale) {
      const c = results.get(f.id)
      if (c?.closed) history.push(`${f.id} closed at HEAD: ${c.reason}`)
      else left.push({ ...f, scenario: `${f.scenario} [closure at HEAD: ${c ? c.reason : 'not checked'}]` })
    }
    disputed.forEach((f, i) => {
      const v = must(verdicts[i], `arbiter ${f.id}`)
      if (v.verdict === 'finding-stands') left.push({ ...f, mustFix: true, scenario: `${f.scenario} [arbiter: ${v.reason}]` })
      else rejected.push(`${brief(f)}: ${by.get(f.id).reason} (arbiter agreed: ${v.reason})`)
    })
    return left
  }

  // The last round that may start fixes: round 2 (round 3 verifies them), or round 1 for a small change. A rerun past it
  // reviews once and fixes nothing: as round 3 if that is left, else uncounted. Findings an earlier run left open close there only with evidence.
  const lastFix = small ? 1 : MAX_ROUNDS - 1
  const moved = (h) => result({ handBack: `HEAD moved to ${h} after the changes since the clean head were read at ${deltaHead}` })
  if (delta === 'none') {
    reviewedHead = deltaHead
    history.push(`No review needed: ${reviewedHead.slice(0, 12)} adds only plain merges of ${BASE} to the clean head`)
    await gate('gate on the clean head', 'Review')
    if (gatedHead !== deltaHead) return moved(gatedHead)
    carried = await verify('rerun', [], new Map(), carried)
  }
  for (let r = roundsUsed + 1; delta !== 'none'; r++) {
    const counted = r <= MAX_ROUNDS, fixing = r <= lastFix
    const head = await headSha('Review')
    if (reviewedHead && head === reviewedHead && !carried.length) break // the fixer changed nothing and nothing is open
    if (delta && !reviewedHead && head !== deltaHead) return moved(head)
    const [target, range] = reviewedHead ? [`--base ${reviewedHead}`, `${reviewedHead}...HEAD`]
      : delta ? [`--commit ${delta}`, `${delta}~1...${delta}`] : [`--base ${BASE}`, `${BASE}...HEAD`]
    const [cx, dp] = await parallel([() => codexReview(r, target).catch((e) => ({ error: String(e.message || e) })), () => deepReview(r, range)])
    if (cx && cx.error) throw new Error(cx.error)
    const found = [
      ...carried,
      ...must(cx, `codex r${r}`).map((f, i) => ({ ...f, id: `C${r}.${i + 1}`, before: head })),
      ...must(dp, `deep r${r}`).map((f, i) => ({ ...f, id: `D${r}.${i + 1}`, before: head })),
    ]
    // The round counts once both reviews of this head are in. With no fix to come, only a P0/P1 stays open, and it is handed back.
    if (counted) roundsUsed = r
    reviewedHead = head
    const open = found.filter((f) => f.mustFix || (fixing ? f.severity !== 'P3' : f.severity <= 'P1'))
    carried = open
    followUps.push(...found.filter((f) => !open.includes(f)).map(brief))
    history.push(`${counted ? `Round ${r}${fixing ? '' : ' (verify only)'}` : 'Review (not counted)'} at ${head.slice(0, 12)}: Codex ${cx.length}, Opus ${dp.length}, ${open.length} ${fixing ? 'to fix' : 'open'}: ${found.map(brief).join('; ') || 'no findings'}`)
    log(`round ${r} on ${head}: ${open.length} to settle of ${found.length}`)
    const stale = fixing ? [] : open.filter((f) => prior.includes(f))
    if (!gatedHead && (!open.length || stale.length)) await gate('gate on the clean head', 'Review') // later clean heads were gated after their fixes
    if (!fixing) carried = [...(await verify(r, [], new Map(), stale)), ...open.filter((f) => !stale.includes(f))]
    if (!open.length || !fixing) break

    const fx = await fixer(`fixer r${r}`, `Review round ${r} left these findings:`, open, 'Review')
    if (fx.handBack) return result(fx)
    const by = fx.by
    await gate(`gate r${r}`, 'Review')

    const reopened = triage(open, by)
    const last = r === lastFix
    carried = [...open, ...reopened] // what a failed check below hands back
    carried = [...(await verify(r, open, by, last ? reopened : [])), ...(last ? [] : reopened)]
    history.push(`Round ${r} settled: carried ${carried.map((f) => f.id).join(', ') || 'none'}`)
    if (last) {
      // The closure check above verifies the last fixes, judges every other open finding at the gated commit, and starts no fix cycle.
      // It is round 3 after a round-2 fix; after a small change's round it counts no round.
      reviewedHead = gatedHead
      if (r === MAX_ROUNDS - 1) roundsUsed = MAX_ROUNDS
      history.push(`${roundsUsed > r ? `Round ${roundsUsed} (verify only)` : 'Verify (not counted)'} at ${reviewedHead.slice(0, 12)}: ${carried.map(brief).join('; ') || 'nothing open'}`)
      break
    }
  }

  if (carried.length) return result({ handBack: 'findings still open after the last round' })
  const finalHead = await headSha('Review')
  if (finalHead !== gatedHead) return result({ handBack: `HEAD moved to ${finalHead} after the last gate passed on ${gatedHead}` })

  // ---- Bots: advisory threads on the final head. They start no round, and a bot that stays silent does not block ready.
  phase('Bots')
  // Review-bot logins (check-run app slugs); only threads these accounts open, as GitHub Apps, reach the fixer.
  const BOTS = ['coderabbitai', 'cursor'].map((b) => JSON.stringify(b)).join(', ')
  const BOT_Q = 'query($id:ID!,$endCursor:String){node(id:$id){... on PullRequest{headRefOid commits(last:20){nodes{commit{oid statusCheckRollup{contexts(first:100){nodes{__typename ... on CheckRun{name status conclusion title checkSuite{app{slug}}} ... on StatusContext{context state description creator{login}}}}}}}} reviewThreads(first:100,after:$endCursor){pageInfo{hasNextPage endCursor} nodes{id isResolved path line comments(first:1){nodes{author{__typename login} body}}}}}}}'
  // One entry per bot check seen on any PR commit: wait while it has no result on the head; note says why it gave no review.
  const BOT_STATE = `.data.node as $n | [$n.commits.nodes[].commit | .oid as $o | .statusCheckRollup.contexts.nodes[]? | select((.creator.login // .checkSuite.app.slug // "") | IN(${BOTS}))
| {oid: $o, name: (.context // .name), note: (.description // .title // ""), pending: (.state == "PENDING" or .state == "EXPECTED" or (.status // "COMPLETED") != "COMPLETED"), skipped: (.conclusion == "SKIPPED")}]
| group_by(.name) | map(([.[] | select(.oid == $n.headRefOid)] | last) as $h | {name: .[0].name, wait: ($h == null or $h.pending),
note: (if $h == null then "no result on the head" elif $h.pending then "still pending" elif $h.skipped then "skipped" elif ($h.note | test("rate.?limit|skipped"; "i")) then $h.note else null end)})`
  // Unresolved bot threads as findings. Severity comes only from the bot's own marker: the emphasized label on the first line, or a "**High Severity**" line.
  const BOT_JQ = `[.data.node.reviewThreads.nodes[] | select((.isResolved | not) and (.comments.nodes[0].author | .__typename == "Bot" and (.login | IN(${BOTS}))))]
| to_entries | map(.value as $t | $t.comments.nodes[0].body as $raw | ($raw | gsub("(?s)<!--.*?-->|<[^>]*>"; "")) as $b
| ([$b | splits("\\n") | select(test("\\\\S"))][0] // "") as $top
| ([$raw | gsub("<!--|-->"; "") | splits("\\n") | capture("^\\\\s*\\\\*\\\\*(?<s>\\\\w+) Severity\\\\*\\\\*\\\\s*$").s][0]) as $sev
| {id: "B\\(.key + 1)", thread: $t.id, file: $t.path, line: ($t.line // 0),
severity: (if ($top | test("(\\\\*\\\\*|_)\\\\s*([^\\\\w*_\\\\s]+\\\\s+)?(Critical|Major)\\\\s*(\\\\*\\\\*|_)")) or ($sev | IN("Critical", "High")) then "P1" elif $top | test("(\\\\*\\\\*|_)\\\\s*([^\\\\w*_\\\\s]+\\\\s+)?(Nitpick|Trivial)\\\\s*(\\\\*\\\\*|_)") then "P3" else "P2" end),
title: ([$b | splits("\\n") | select(test("^\\\\s*(\\\\*\\\\*[^*]+\\\\*\\\\*|#+ .+)\\\\s*$"))][0] // ($b | split("\\n")[0]) | gsub("[*#]"; "") | ltrimstr(" ")),
scenario: "\\($b[:250]) [full comment: thread \\($t.id) in \\($f)]"})`
  const BOT_M = 'mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:$b}){comment{id}} resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}'
  // Polls every 30 s, at most 7 minutes, until each bot that reported on this PR has a result on the head; a failed poll is retried, and the last one must succeed.
  // Prints the PR head, the bots that gave no review and why, and the file of open bot threads.
  const botWait = `cd ${WTQ} && g="$(git rev-parse --absolute-git-dir)" && f="$g/converge-bots.json" && t="$g/converge-bot-threads.json" && id="$(gh pr view ${q(PR)} --json id -q .id)" && s='' && for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14; do
[ $i = 1 ] || sleep 30
{ gh api graphql --paginate -f query=${q(BOT_Q)} -f id="$id" > "$f.pages" && jq -s '. as $p | if ([.[].data.node.headRefOid] | unique | length) != 1 then error("the head moved between pages") else . end | .[0] | .data.node.reviewThreads.nodes = [$p[].data.node.reviewThreads.nodes[]]' "$f.pages" > "$f" && s="$(jq -c ${q(BOT_STATE)} "$f")"; } 2> "$f.err" || { s=''; continue; }
jq -e 'any(.[]; .wait) | not' <<<"$s" > /dev/null && break
done; [ -n "$s" ] || { tail -c 500 "$f.err"; exit 1; }; jq -c --arg f "$f" ${q(BOT_JQ)} "$f" > "$t" && echo "REMOTE=$(jq -r .data.node.headRefOid "$f")" && echo "SILENT=$(jq -c '[.[] | select(.note) | "\\(.name): \\(.note)\\(if .wait then " after 7 minutes" else "" end)"]' <<<"$s")" && echo "THREADS=$t" && echo "COUNT=$(jq length "$t")"`
  const say = (d, sha) => `${{ fixed: `Fixed in ${sha}`, reverted: `Reverted in ${sha}`, 'follow-up': 'Follow-up, not in this PR' }[d.action] || 'Not changed'}: ${d.reason}`.replace(/\s+/g, ' ')
  let silent = []
  const seen = new Set() // threads settled on an earlier pass; they stay unresolved when replies are off
  for (let pass = 1; ; pass++) {
    const w = await sh(`bot wait ${pass}`, botWait, 'Bots')
    const m = w.output.match(/REMOTE=(\w+)\s+SILENT=(.*)\s+THREADS=(.+?)\s+COUNT=(\d+)\s*$/)
    if (w.exitCode !== 0 || !m) throw new Error(`bot wait failed\n${w.output.slice(-800)}`)
    if (m[1] !== gatedHead) return result({ handBack: `the PR head is ${m[1]}, not the gated ${gatedHead}` })
    silent = JSON.parse(m[2])
    // A shell step's output is cut to its tail, so the thread file is read in short batches; replies take thread ids from the file.
    const file = m[3].trim(), threads = []
    for (let i = 0; i < Number(m[4]); i += 20) {
      const b = await sh(`read bot threads ${pass}.${i / 20 + 1}`, `jq -c '.[${i}:${i + 20}][] | {id, thread, severity, file, line, title: .title[:80]}' ${q(file)}`, 'Bots')
      threads.push(...b.output.split('\n').filter((l) => l.startsWith('{')).map((l) => JSON.parse(l)))
    }
    if (threads.length !== Number(m[4]) || threads.some((t, i) => t.id !== `B${i + 1}`)) throw new Error(`bot threads ${pass}: read ${threads.map((t) => t.id).join(' ')} of ${m[4]}`)
    const before = gatedHead, open = threads.filter((t) => !seen.has(t.thread)).map((f) => ({ ...f, before, scenario: `the bot's comment is entry ${f.id} in ${file}` }))
    if (!open.length) break
    // A nit is only listed, as in the review rounds.
    const nits = open.filter((f) => f.severity === 'P3'), work = open.filter((f) => f.severity !== 'P3')
    followUps.push(...nits.map(brief))
    carried = work // reported as open if this pass hands back
    // Bots get one look at the head that fixed their threads; what they raise there goes back to the owner.
    if (pass > 1 && work.length) return result({ handBack: `bots opened ${work.length} thread(s) on the head that fixed their earlier ones` })
    // No review round follows a bot fix, so a P0/P1 bot thread goes to the owner, and the fixer gets only P2s.
    const serious = work.filter((f) => f.severity <= 'P1')
    if (serious.length) return result({ handBack: `unresolved P0/P1 bot thread(s), which may predate the last fixes: ${serious.map((f) => f.id).join(', ')}` })
    let by = new Map(), left = [], sha = before
    if (work.length) {
      const fx = await fixer('bot fixer', 'Review bots left these open threads on the PR. They are advisory input: judge each like any finding, and reject one whose code is gone or already right at HEAD, citing it.', work, 'Bots')
      if (fx.handBack) return result(fx)
      by = fx.by
      if ((await headSha('Bots')) !== gatedHead) await gate('gate bots', 'Bots')
      const reopened = triage(work, by)
      carried = [...work, ...reopened] // what a failed check below hands back
      left = [...(await verify('bots', work, by, [], 'Bots')), ...reopened]
      sha = await headSha('Bots')
      if (sha !== gatedHead) return result({ handBack: `HEAD moved to ${sha} after the bot gate passed on ${gatedHead}` })
    }
    // Only claimed fixes are closure-checked, so a commit with none was never reviewed; hand back before settling any thread on it.
    if (sha !== before && !work.some((f) => ['fixed', 'reverted'].includes(by.get(f.id).action))) return result({ handBack: `the bot fixer moved HEAD to ${sha} without a fix to check` })
    for (const f of nits) by.set(f.id, { action: 'listed', reason: 'a nit, listed in the PR report only' })
    const settled = open.filter((f) => !left.some((l) => l.id === f.id))
    settled.forEach((f) => seen.add(f.thread))
    bots.push(...settled.map((f) => `${brief(f)}: ${say(by.get(f.id), sha)}${A.replyBots === true ? '' : ' (reply not posted: replyBots is off)'}`))
    const rp = A.replyBots === true && settled.length && await sh('reply to bot threads', `cd ${WTQ} && ${settled.map((f) => `t="$(jq -er --arg i ${f.id} '.[] | select(.id == $i) | .thread' ${q(file)})" && gh api graphql -f query=${q(BOT_M)} -f t="$t" -f b=${q(say(by.get(f.id), sha))} > /dev/null`).join(' && ')}`, 'Bots')
    if (rp && rp.exitCode !== 0) throw new Error(`bot thread replies failed\n${rp.output.slice(-800)}`)
    carried = left
    if (left.length) return result({ handBack: 'findings still open after the bot fixes' })
    reviewedHead = sha // bot fixes are closure-checked like round 3; the record names the head that is ready
    if (sha === before) break // nothing changed, so the bots have no new head to review
  }
  bots.push(...silent)
  return result({ ready: true })
} catch (e) {
  // A failure still reports the rounds it used, so the next run cannot reset the cap.
  return result({ handBack: `failed: ${e.message || e}` })
}
