export const meta = {
  name: 'converge-pr',
  description: 'Blind size check, then at most 3 review rounds (Codex Sol + Opus) with a fresh fixer, closure checks and arbiters, on one open PR branch',
  whenToUse: 'Take a built PR branch to ready under the delivery-loop rules. args: {wt, base, pr, gate, done, budget: {lines, files?, concepts?}, rules?, notes? (builder context, not decisions), roundsUsed?, skipSizeCheck?}. One run per PR: pass roundsUsed from the PR body, and a PR that already used rounds is handed back. Record the returned roundsUsed, any "Over budget" line from history, and the bots summary in the PR body.',
  phases: [
    { title: 'Size check', detail: 'a fresh reviewer sees only the done lines and the diff; one rewrite if the smallest version is 2/3 or less' },
    { title: 'Review', detail: 'round 1 the whole head, round 2 the fixes, round 3 verify only; fresh fixer, closure checks, arbiters' },
    { title: 'Bots', detail: 'wait for the review bots on the final head; fix or reject each open bot thread, reply and resolve it' },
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
const MAX_ROUNDS = 3
// The round count belongs to the PR. Rounds never resume: a PR that already used any goes back to the owner.
const USED = A.roundsUsed || 0

const str = { type: 'string' }, num = { type: 'number' }, bool = { type: 'boolean' }
const obj = (properties, required = Object.keys(properties)) => ({ type: 'object', properties, required })
const arr = (items) => ({ type: 'array', items })
const FINDING = obj({ severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] }, file: str, line: num, title: str, scenario: str, causedBy: str }, ['severity', 'file', 'title', 'scenario'])
const FINDINGS = obj({ findings: arr(FINDING) })
const CODEX = obj({ complete: bool, findings: arr(FINDING) })
const SH = obj({ exitCode: num, output: str })
const PATHS = obj({ paths: arr(str) })
const SIZE = obj({ smallestLines: num, design: str, elsewhere: str })
const FIXED = obj({
  outcome: { type: 'string', enum: ['done', 'blocked'] }, reason: str,
  dispositions: arr(obj({ id: str, action: { type: 'string', enum: ['fixed', 'reverted', 'rejected', 'follow-up'] }, reason: str, test: str, causedBy: str }, ['id', 'action', 'reason'])),
}, ['outcome', 'reason', 'dispositions'])
const VERDICT = obj({ verdict: { type: 'string', enum: ['finding-stands', 'rejection-valid'] }, reason: str })
const BOT_FINDINGS = obj({ findings: arr(obj({ ...FINDING.properties, thread: str }, [...FINDING.required, 'thread'])) })
const CLOSURE = obj({ results: arr(obj({ id: str, closed: bool, reason: str })) })

const brief = (f) => `${f.id} ${f.severity} ${f.file}${f.line ? `:${f.line}` : ''}: ${f.title}`
const opus = (prompt, label, schema, phase) => agent(prompt, { label, model: 'opus', effort: 'high', schema, phase })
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
  const m = r.output.match(/LOG=(.+)\s+EXIT=(\d+)\s*$/)
  if (!m) throw new Error(`${label}: exit code not seen: ${r.output.slice(-800)}`)
  if (m[2] !== '0') {
    const t = await sh(`${label} log`, `tail -c 3000 ${q(m[1].trim())}`, phase)
    throw new Error(`${label} failed (exit ${m[2]}), log ${m[1].trim()}: ${t.output.slice(-1500)}`)
  }
  const c = await sh(`${label} pushed`, `cd ${WTQ} && test -z "$(git status --porcelain)" && test "$(git rev-parse HEAD)" = "$(git rev-parse @{u})" && git rev-parse HEAD`, phase)
  if (c.exitCode !== 0) throw new Error(`${label}: the worktree is dirty or HEAD is not pushed`)
  gatedHead = c.output.trim().split('\n').pop()
}
const headSha = async (phase) => (await sh('head', `git -C ${WTQ} rev-parse HEAD`, phase)).output.trim().split('\n').pop()
// An agent only names the excluded paths; git and awk do the count.
const nonTestLines = async (label, phase) => {
  const skip = must(await agent(`Run \`git -C ${WTQ} -c core.quotePath=false diff --name-only ${BASE}...HEAD\`. Return the printed paths that are test files, fixtures, snapshots, lockfiles or generated files, exactly as printed, and nothing else.`, { label: `${label}: exclusions`, model: 'sonnet', effort: 'low', schema: PATHS, phase }), label).paths
  const run = await sh(label, `set -o pipefail; cd ${WTQ} && { printf '%s\\n' ${skip.map(q).join(' ')}; echo '--counted--'; git -c core.quotePath=false diff --numstat ${BASE}...HEAD; } | awk -F'\\t' 'm==0 { if ($0 == "--counted--") m = 1; else x[$0] = 1; next } $1 != "-" && !($3 in x) { s += $1 + $2 } END { print s + 0 }'`, phase)
  const lines = Number(run.output.trim().split('\n').pop())
  if (run.exitCode !== 0 || !Number.isFinite(lines)) throw new Error(`${label} failed: ${run.output.slice(-800)}`)
  return lines
}

let roundsUsed = 0, reviewedHead = null, carried = []
const fixed = [], rejected = [], followUps = [], history = [], bots = { reviewers: [], threads: [] }
const result = (extra) => ({ ready: false, roundsUsed, reviewedHead, open: carried.map(({ id, severity, file, line, title, scenario }) => ({ id, severity, file, line, title, scenario })), fixed: fixed.map((f) => `${brief(f)} (test: ${f.test})`), rejected, followUps, history, bots, ...extra })
if (USED > 0) return { ready: false, roundsUsed: USED, handBack: `this PR already used ${USED} review round(s); the owner decides what runs next` }

const rules = `You work in the worktree ${WT} (PR ${PR}). Follow ${RULES} and the delivery-loop skill (engineering-workflows). Never force-push, merge or push to the default branch. Commit and push normally. Before returning, run the gate and make it pass: ${GATE}.${NOTES}`

// ---- Size check: blind to the design and the author's case. Runs once, before round 1.
// Fetch once so the size check and both reviewers compare against the same base.
const fetched = await sh('fetch base', `git -C ${WTQ} fetch -q origin`, 'Review')
if (fetched.exitCode !== 0) throw new Error(`git fetch failed: ${fetched.output.slice(-800)}`)

if (!A.skipSizeCheck) {
  phase('Size check')
  const before = await nonTestLines('count lines', 'Size check')
  const est = must(await opus(`You are a blind size reviewer in fresh context, read-only: never edit, commit or push. You see only the done lines and the diff; do not read the PR body, issue, commit messages or any design note.
Done lines:\n${DONE}\nBudget: ${JSON.stringify(BUDGET)}
The change is \`git -C ${WTQ} diff ${BASE}...HEAD\` (${before} non-test lines). If the simplify-diff skill (engineering-workflows) is available, apply it.
First check placement: does another component in the workspace (another repo, service or API) already own or serve the data this change needs, so the done lines could be met there with much less? If so, elsewhere: where and roughly how small; otherwise elsewhere is empty.
smallestLines: your estimate for the smallest correct version that meets every done line here, in added plus removed non-test lines. design: that version, concretely (what to delete, merge or replace). No bug or style findings.`, 'size check', SIZE, 'Size check'), 'size check')
  history.push(`Size check: ${before} lines, smallest ${est.smallestLines}`)
  // A smaller home in another component is a placement decision for whoever owns the PR, not a rewrite here.
  if (est.elsewhere?.trim()) return result({ handBack: `belongs elsewhere: ${est.elsewhere.trim()}` })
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
}

// ---- Review: round 1 the whole head, round 2 the fixes, round 3 verify only.
phase('Review')
const reviewFrom = history.length // the deep reviewer sees review rounds only, not the size check
const codexReview = async (r, base) => {
  const run = await sh(`codex review r${r}`, `cd ${WTQ} && f="$(git rev-parse --absolute-git-dir)/codex-review-r${r}.md" && codex review --base ${base} -c model="gpt-6.2-sol" -c review_model="gpt-6.2-sol" -c model_reasoning_effort="high" < /dev/null > "$f" 2>&1; echo "EXIT=$?"; echo "FILE=$f"`, 'Review')
  const m = run.output.match(/EXIT=(\d+)\s+FILE=(.+)/)
  if (!m || m[1] !== '0') throw new Error(`codex review r${r} failed: ${run.output.slice(-800)}`)
  const out = must(await agent(`Read the file ${m[2].trim()}. It is a Codex code review; its final answer starts after the last line that is exactly "codex". complete=false if there is no such final answer or the run ended in an error. Otherwise convert each finding in the final answer verbatim: severity from its [P0]-[P3] tag, file path relative to ${WT}, line, title, and the full explanation as scenario. A final answer with no findings is complete with an empty list. Do not add, drop or judge findings.`, { label: `convert codex r${r}`, model: 'sonnet', effort: 'low', schema: CODEX, phase: 'Review' }), `convert codex r${r}`)
  if (!out.complete) throw new Error(`codex review r${r} produced no final answer; an empty run is not a clean review`)
  return out.findings
}
// Bare on purpose: no rules, focus list or builder narrative. Round 2+ adds only the review history and fix ids.
const deepReview = async (r, base) => must(await opus(`Review PR ${PR} in ${WT}: \`git diff ${base}...HEAD\`. Read-only: never edit, commit or push.${r > 1 ? `
That diff is the fixes since the last round; read \`git diff ${BASE}...HEAD\` for context. If a finding is caused by one of these fixes, set causedBy to its id: ${fixed.map((f) => f.id).join(', ') || 'none'}
Earlier rounds:\n${history.slice(reviewFrom).join('\n')}\nRaise a rejected finding again only with new evidence.` : ''}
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

// Verify fixes and reverts, and arbitrate disputed P0/P1s and must-fix findings; the rest carries over.
// stale: findings with no fix claimed that round 3 still judges against HEAD, since no round follows it.
async function verify(r, open, by, stale, phase = 'Review') {
  const claims = open.filter((f) => ['fixed', 'reverted'].includes(by.get(f.id).action))
  const disputed = open.filter((f) => by.get(f.id).action === 'rejected' && (f.severity <= 'P1' || f.mustFix))
  const [checked, ...verdicts] = await parallel([
    () => claims.length || stale.length ? opus(`You check claimed fixes in fresh context, read-only in ${WT}: never edit, commit or push there.
Each claim's "before" is the commit the finding was raised on; its change is \`git diff <before>...HEAD\`.
Claims: ${JSON.stringify(claims.map((f) => ({ ...f, action: by.get(f.id).action, causedBy: by.get(f.id).causedBy || f.causedBy, test: by.get(f.id).test || 'none named' })))}
For each id decide from the code at HEAD whether the finding is resolved. For "reverted", check the earlier fix named in causedBy is fully undone and the finding is gone. For "fixed", run its named test on both versions in a throwaway copy (\`git -C ${WTQ} worktree add --detach <tmp> HEAD\`; run the test; check out the non-test files from "before" and run it again; remove the copy); the old-code run must fail on an assertion about the reported behavior, not on build or setup. A P2 fix must only change, narrow or delete code: closed=false if it adds state, a timer, a flag, a lock or a layer. closed=false (with reason) also if unresolved, the test fails at HEAD, or a test was possible but none fails that way on the old code.${stale.length ? `
No fix is claimed for these: ${JSON.stringify(stale)}
For each, closed=true only when the code it targets no longer exists at HEAD or no longer behaves as described; the reason must cite the evidence (file:line at HEAD, or the commit that removed the code). If its scenario records a failed closure, the fix that failed it must also be gone. Otherwise closed=false.` : ''} One result per id.`, `closure ${r}`, CLOSURE, phase) : Promise.resolve({ results: [] }),
    ...disputed.map((f) => () => arbiter(f, by.get(f.id).reason, phase)),
  ])
  const results = new Map(must(checked, `closure ${r}`).results.map((c) => [c.id, c]))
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

while (roundsUsed < MAX_ROUNDS - 1) {
  const r = roundsUsed + 1
  const head = await headSha('Review')
  if (r > 1 && head === reviewedHead && !carried.length) break // the fixer changed nothing and nothing is open
  const base = r === 1 ? BASE : reviewedHead
  const [cx, dp] = await parallel([() => codexReview(r, base).catch((e) => ({ error: String(e.message || e) })), () => deepReview(r, base)])
  if (cx && cx.error) throw new Error(cx.error)
  const found = [
    ...carried,
    ...must(cx, `codex r${r}`).map((f, i) => ({ ...f, id: `C${r}.${i + 1}`, before: head })),
    ...must(dp, `deep r${r}`).map((f, i) => ({ ...f, id: `D${r}.${i + 1}`, before: head })),
  ]
  // The round counts once both reviews of this head are in.
  roundsUsed = r
  reviewedHead = head
  const open = found.filter((f) => f.mustFix || f.severity !== 'P3')
  carried = open
  followUps.push(...found.filter((f) => !open.includes(f)).map(brief))
  history.push(`Round ${r}: ${found.map(brief).join('; ') || 'no findings'}`)
  log(`round ${r} on ${head}: ${open.length} to settle of ${found.length}`)
  if (!open.length) {
    if (r === 1) await gate('gate on the clean head', 'Review') // later clean heads were gated after their fixes
    break
  }

  const fx = await fixer(`fixer r${r}`, `Review round ${r} left these findings:`, open, 'Review')
  if (fx.handBack) return result(fx)
  const by = fx.by
  await gate(`gate r${r}`, 'Review')

  const reopened = []
  for (const f of open) {
    const d = by.get(f.id)
    const cause = d.causedBy || f.causedBy
    const orig = d.action === 'reverted' && fixed.find((x) => x.id === cause)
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
    fixed.splice(fixed.indexOf(orig), 1)
    history.push(`${f.id} reverted ${cause}: ${d.reason}`)
    if (orig.severity <= 'P1') reopened.push({ ...orig, mustFix: true, scenario: `${orig.scenario} [fix reverted: ${d.reason}]` })
    else followUps.push(`${brief(orig)}: fix reverted, ${d.reason}`)
  }
  const last = r === MAX_ROUNDS - 1
  carried = [...(await verify(`r${r}`, open, by, last ? reopened : [])), ...(last ? [] : reopened)]
  history.push(`Round ${r} settled: carried ${carried.map((f) => f.id).join(', ') || 'none'}`)
  if (last) {
    // The closure check above is round 3: it verifies the round-2 fixes, judges every other open finding at HEAD, and starts no fix cycle.
    roundsUsed = MAX_ROUNDS
    reviewedHead = await headSha('Review')
    history.push(`Round 3 (verify only): ${carried.map(brief).join('; ') || 'nothing open'}`)
  }
}

if (carried.length) return result({ handBack: 'findings still open after the last round' })
const finalHead = await headSha('Review')
if (finalHead !== gatedHead) return result({ handBack: `HEAD moved to ${finalHead} after the last gate passed on ${gatedHead}` })

// ---- Bots: advisory threads on the final head. They start no round, and a bot that stays silent does not block ready.
phase('Bots')
const BOT_Q = `query($id:ID!){node(id:$id){... on PullRequest{reviews(last:100){nodes{author{__typename login} commit{oid}}}
commits(last:1){nodes{commit{oid statusCheckRollup{contexts(first:100){nodes{... on CheckRun{name status} ... on StatusContext{context state}}}}}}}
reviewThreads(last:100){nodes{id isResolved path line comments(first:1){nodes{author{__typename login} body}}}}}}}`
// A bot that reviewed this PR is settled on HEAD once it reviews HEAD or its check on HEAD finishes (done, skipped or rate-limited).
const BOT_JQ = `def bot: .author | (.__typename == "Bot" or ((.login // "") | test("coderabbit|cursor|bugbot|\\\\[bot\\\\]$"; "i")));
def key: ascii_downcase | [match("coderabbit|cursor|bugbot").string][0];
.data.node as $p | $p.commits.nodes[0].commit as $c | if $threads then
[$p.reviewThreads.nodes[] | select((.isResolved | not) and (.comments.nodes[0] | bot)) | {thread: .id, path, line, body: .comments.nodes[0].body}]
else [$p.reviews.nodes[] | select(bot) | .author.login] | unique | map(. as $b | {bot: $b, state: (
if $c.oid != $h then "waiting"
elif any($p.reviews.nodes[]; .author.login == $b and .commit.oid == $h) then "reviewed"
elif ($b | key) != null and any($c.statusCheckRollup.contexts.nodes[]?; ((.name // .context // "") | key) == ($b | key)
  and (.status == "COMPLETED" or ((.state // "PENDING") | IN("PENDING", "EXPECTED") | not))) then "check finished without a review"
else "waiting" end)}) end`
const BOT_M = 'mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:$b}){comment{id}} resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}'
// Polls every 30 s for at most 7 minutes, then lists the unresolved bot threads.
const botWait = `cd ${WTQ} && g="$(git rev-parse --absolute-git-dir)" && id="$(gh pr view ${q(PR)} --json id -q .id)" && h="$(git rev-parse HEAD)" && for i in 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14; do
[ $i = 0 ] || sleep 30
gh api graphql -f query=${q(BOT_Q)} -f id="$id" > "$g/converge-bots.json" || exit 1
s="$(jq -c --arg h "$h" --argjson threads false ${q(BOT_JQ)} "$g/converge-bots.json")" || exit 1
case "$s" in *'"waiting"'*) ;; *) break ;; esac
done && jq --arg h "$h" --argjson threads true ${q(BOT_JQ)} "$g/converge-bots.json" > "$g/converge-bot-threads.json" && echo "THREADS=$g/converge-bot-threads.json" && echo "COUNT=$(jq length "$g/converge-bot-threads.json")" && echo "REMOTE=$(jq -r '.data.node.commits.nodes[0].commit.oid' "$g/converge-bots.json")" && echo "BOTS=$s"`
for (let pass = 1; ; pass++) {
  const w = await sh(`bot wait ${pass}`, botWait, 'Bots')
  const m = w.output.match(/THREADS=(.+)\s+COUNT=(\d+)\s+REMOTE=(\w+)\s+BOTS=(.+?)\s*$/)
  if (w.exitCode !== 0 || !m) throw new Error(`bot wait failed: ${w.output.slice(-800)}`)
  if (m[3] !== gatedHead) return result({ handBack: `the PR head is ${m[3]}, not the gated ${gatedHead}` })
  bots.reviewers = JSON.parse(m[4]).map((b) => ({ ...b, state: b.state === 'waiting' ? 'silent on this head after 7 minutes' : b.state }))
  if (m[2] === '0') break
  // Bots get one look at the head that fixed their threads; what they raise there goes back to the owner.
  if (pass > 1) return result({ handBack: `bots opened ${m[2]} thread(s) on the head that fixed their earlier ones` })
  const before = await headSha('Bots')
  const cv = must(await agent(`Read the file ${m[1].trim()}: a JSON list of unresolved review-bot threads on PR ${PR}. Return one finding per thread, in order, without adding, dropping, merging or judging any: thread is its id, file its path, line its line, title a one-line summary, scenario the comment body without HTML comments or boilerplate, severity from the bot's own tag: Critical, High or Major is P1; Medium, Minor or Potential issue is P2; Low, Nitpick, Trivial or no tag is P3.`, { label: 'convert bot threads', model: 'sonnet', effort: 'low', schema: BOT_FINDINGS, phase: 'Bots' }), 'convert bot threads')
  if (cv.findings.length !== Number(m[2])) throw new Error(`bot thread conversion returned ${cv.findings.length} of ${m[2]}`)
  const open = cv.findings.map((f, i) => ({ ...f, id: `B${i + 1}`, before }))
  carried = open // reported as open if this pass hands back
  const fx = await fixer('bot fixer', 'Review bots left these open threads on the PR. They are advisory input: judge each like any finding, and reject one whose code is gone or already right at HEAD, citing it.', open, 'Bots')
  if (fx.handBack) return result(fx)
  const parked = open.filter((f) => fx.by.get(f.id).action === 'reverted' || (fx.by.get(f.id).action === 'follow-up' && f.severity <= 'P1'))
  if (parked.length) return result({ handBack: `bot fixer reverted or parked ${parked.map(brief).join('; ')}` })
  if ((await headSha('Bots')) !== gatedHead) await gate('gate bots', 'Bots')
  const left = await verify('bots', open, fx.by, [], 'Bots')
  const sha = await headSha('Bots')
  if (sha !== gatedHead) return result({ handBack: `HEAD moved to ${sha} after the bot gate passed on ${gatedHead}` })
  const say = (f) => { const d = fx.by.get(f.id); return `${d.action === 'fixed' ? `Fixed in ${sha}` : d.action === 'follow-up' ? 'Follow-up, not in this PR' : 'Not changed'}: ${d.reason}`.replace(/\s+/g, ' ') }
  const settled = open.filter((f) => !left.some((l) => l.id === f.id))
  bots.threads.push(...settled.map((f) => `${brief(f)}: ${say(f)}`))
  if (settled.length) {
    const rp = await sh('reply to bot threads', `cd ${WTQ} && ${settled.map((f) => `gh api graphql -f query=${q(BOT_M)} -f t=${q(f.thread)} -f b=${q(say(f))} > /dev/null`).join(' && ')}`, 'Bots')
    if (rp.exitCode !== 0) throw new Error(`bot thread replies failed: ${rp.output.slice(-800)}`)
  }
  carried = left
  if (left.length) return result({ handBack: 'bot findings still open after their fix' })
  if (sha === before) break // nothing changed, so the bots have no new head to review
}
return result({ ready: true })
