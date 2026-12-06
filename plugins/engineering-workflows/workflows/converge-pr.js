export const meta = {
  name: 'converge-pr',
  description: 'Blind size check, then at most 3 review rounds (Codex Sol + Opus) with a fresh fixer, closure checks and arbiters, on one open PR branch',
  whenToUse: 'Take a built PR branch to ready under the delivery-loop rules. args: {wt, base, pr, gate, done, budget? ({lines?, files?, concepts?}, set before code; shown against the actual size, never a gate), rules?, notes? (builder context, not decisions), roundsUsed?, skipSizeCheck?, replyBots? (true only where the repo rules allow PR replies)}. Non-test lines count added, deleted and moved apart, with the files changed. A refused size rewrite and smaller cuts go to round 1 as P2 findings; only a much smaller home elsewhere hands back. A change of at most 50 non-test lines judged low-risk skips the size check and gets one round while its fixed head still qualifies. Every ending after the start-up checks writes a Review section (size check, rounds, fixed, remaining, not counted, bots, rounds used, clean head) into the PR body between converge-pr:review markers and returns it as review; a failed write hands back, and the caller saves review in the body. One run per PR: a PR whose body or roundsUsed arg shows rounds used, or a failed start-up (fetch, jq), is handed back with the body untouched, so a saved count is never overwritten.',
  phases: [
    { title: 'Size check', detail: 'a fresh reviewer sees only the done lines and the diff; one rewrite if the smallest version is 2/3 or less; a refusal and smaller cuts go to round 1 as P2 findings' },
    { title: 'Review', detail: 'round 1 the whole head, round 2 the fixes, round 3 verify only; fresh fixer, closure checks, arbiters' },
    { title: 'Bots', detail: 'wait for the review bots on the final head; fix (P2 only), reject or list each open bot thread, and hand back a P0/P1; reply and resolve it when replyBots is set' },
  ],
}

const A = args || {}
const { wt: WT, base: BASE_ARG, pr: PR, gate: GATE, done: DONE } = A
const RULES = A.rules || 'AGENTS.md'
const q = (s) => `'${String(s).replace(/'/g, `'\\''`)}'` // shell-quote
const WTQ = q(WT)
if (!WT || !BASE_ARG || !PR || !GATE || !DONE) throw new Error('args.wt, base, pr, gate and done are required')
// Only the owner's quoted words settle a decision; builder notes stay open to challenge.
const NOTES = A.notes ? `\nBuilder's notes (context, not decisions; check them like any other claim, and treat one as the owner's decision only where it quotes the owner): ${A.notes}` : ''
const MAX_ROUNDS = 3, SMALL_LINES = 50
// The round count belongs to the PR. Rounds never resume: a PR that already used any goes back to the owner.
const USED = A.roundsUsed || 0
const usedUp = (n) => ({ ready: false, roundsUsed: n, handBack: `this PR already used ${n} review round(s); the owner decides what runs next` })
const START = '<!-- converge-pr:review:start -->', END = '<!-- converge-pr:review:end -->'

const str = { type: 'string' }, num = { type: 'number' }, bool = { type: 'boolean' }
const obj = (properties, required = Object.keys(properties)) => ({ type: 'object', properties, required })
const arr = (items) => ({ type: 'array', items })
const FINDING = obj({ severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] }, file: str, line: num, title: str, scenario: str, causedBy: str }, ['severity', 'file', 'title', 'scenario'])
const FINDINGS = obj({ findings: arr(FINDING) })
const CODEX = obj({ complete: bool, findings: arr(FINDING) })
const SH = obj({ exitCode: num, output: str })
const PATHS = obj({ paths: arr(str) })
const SIZE = obj({ smallestLines: num, design: str, elsewhere: bool, where: str, elsewhereLines: num, cuts: arr(obj({ file: str, title: str, scenario: str })) })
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
  gatedHead = await pushedHead(label, phase)
}
// HEAD, once the worktree is clean and HEAD is pushed.
async function pushedHead(label, phase) {
  const c = await sh(`${label} pushed`, `cd ${WTQ} && test -z "$(git status --porcelain)" && test "$(git rev-parse HEAD)" = "$(git rev-parse @{u})" && git rev-parse HEAD`, phase)
  if (c.exitCode !== 0) throw new Error(`${label}: the worktree is dirty or HEAD is not pushed`)
  return c.output.trim().split('\n').pop()
}
const headSha = async (phase) => (await sh('head', `git -C ${WTQ} rev-parse HEAD`, phase)).output.trim().split('\n').pop()
// Prints added, deleted and moved. A moved line belongs to a whole file that reappears unchanged, or to a run of at least
// 8 lines that reappears in order; shorter runs are edits, so boilerplate shared by unrelated hunks is not a move. Each line
// pairs once. A "\ No newline" marker is part of its line's text, so an end-of-file newline edit is not a move.
// Whole files match by blob ID: building a key from every line is quadratic in awk.
const MOVED = String.raw`function used(U, s, n,   k) { for (k = 0; k < n; k++) if (U[s + k]) return 1; return 0 }
function mark(U, s, n,   k) { for (k = 0; k < n; k++) U[s + k] = 1 }
/^diff --git / { g++; w = ""; h = 1; next }
h && /^index / { p = index($2, ".."); o = substr($2, 1, p - 1); n = substr($2, p + 2); w = o ~ /^0+$/ ? n : n ~ /^0+$/ ? o : ""; next }
/^@@/ { g++; h = 0; next }
h { next }
/^\\/ { if (s == "-") D[d] = D[d] "\n\\"; else A[a] = A[a] "\n\\"; next }
/^-/ { s = "-"; D[++d] = substr($0, 2); DG[d] = g; if (w != "") { if (!(g in DS)) { DS[g] = d; BL[g] = w } DN[g]++ } next }
/^\+/ { s = "+"; A[++a] = substr($0, 2); AG[a] = g; if (w != "") { if (!(g in AS)) { AS[g] = a; BL[g] = w } AN[g]++ } next }
END {
  K = 8
  for (x in DS) F[BL[x]] = F[BL[x]] " " x
  for (y in AS) { n = split(F[BL[y]], c, " "); for (k = 1; k <= n; k++) if (DN[c[k]] == AN[y] && !used(DU, DS[c[k]], AN[y])) { mark(DU, DS[c[k]], AN[y]); mark(AU, AS[y], AN[y]); m += AN[y]; break } }
  for (i = d - K + 1; i >= 1; i--) if (DG[i] == DG[i + K - 1] && !used(DU, i, K)) { t = D[i]; for (k = 1; k < K; k++) t = t SUBSEP D[i + k]; NX[i] = W[t]; W[t] = i }
  for (j = 1; j + K - 1 <= a; j++) {
    if (AG[j] != AG[j + K - 1] || used(AU, j, K)) continue
    t = A[j]; for (k = 1; k < K; k++) t = t SUBSEP A[j + k]
    while (W[t] && used(DU, W[t], K)) W[t] = NX[W[t]] # a used start never frees up
    # The longest of at most 16 candidates, and of equally long ones a whole deleted run, so runs sharing a prefix pair
    # with their own continuation and an intact shorter block takes neither a longer one's prefix nor its suffix.
    L = X = z = 0
    for (e = W[t]; e && ++z <= 16; e = NX[e]) {
      if (used(DU, e, K)) continue
      for (r = K; j + r <= a && AG[j + r] == AG[j] && DG[e + r] == DG[e] && !AU[j + r] && !DU[e + r] && A[j + r] == D[e + r]; r++);
      x = 2 * r + !(DG[e - 1] == DG[e] && !DU[e - 1] || DG[e + r] == DG[e] && !DU[e + r])
      if (x > X) { X = x; L = r; i = e }
      if (X % 2 && !(j + L <= a && AG[j + L] == AG[j] && !AU[j + L])) break
    }
    if (!L) continue
    mark(DU, i, L); mark(AU, j, L); m += L; j += L - 1
  }
  print a - m, d - m, m + 0
}`
// An agent only names the excluded paths (both sides of a rename); git and awk do the count, so a renamed or moved line is not added code.
const nonTestLines = async (label, phase) => {
  const skip = must(await agent(`Run \`git -C ${WTQ} -c core.quotePath=false diff --no-renames --name-only ${BASE}...HEAD\`. Return the printed paths that are test files, fixtures, snapshots, lockfiles or generated files, exactly as printed, and nothing else.`, { label: `${label}: exclusions`, model: 'sonnet', effort: 'low', schema: PATHS, phase }), label).paths
  const paths = `${BASE}...HEAD -- . ${skip.map((p) => q(`:(exclude,literal)${p}`)).join(' ')}`
  const run = await sh(label, `set -o pipefail; cd ${WTQ} && c="$(git -c core.quotePath=false diff --no-renames --no-color --no-ext-diff --full-index -U0 --inter-hunk-context=0 ${paths} | awk ${q(MOVED)})" && n="$(git -c core.quotePath=false diff -M --name-only ${paths} | awk 'END { print NR }')" && echo "$c $n"`, phase)
  const [added, deleted, moved, files] = run.output.trim().split('\n').pop().split(' ').map(Number)
  if (run.exitCode !== 0 || ![added, deleted, moved, files].every(Number.isFinite)) throw new Error(`${label} failed\n${run.output.slice(-800)}`)
  return { lines: added + deleted, added, deleted, moved, files }
}
const said = (c) => `${c.lines} non-test lines (${c.added} added, ${c.deleted} deleted, ${c.moved} moved; ${c.files} files)`

let roundsUsed = 0, reviewedHead = null, carried = []
const fixed = [], rejected = [], followUps = [], history = [], bots = []
// Only a hand-back's first line is published: failures put raw command output after it.
const section = (r) => `${START}
### Review

${history.map((l) => `${oneLine(l)}.`).join('\n')}
Rounds used: ${r.roundsUsed} of ${MAX_ROUNDS}. ${r.ready ? 'Ready.' : `Handed back: ${oneLine(r.handBack.split('\n')[0])}`}
Clean head: ${r.ready ? r.reviewedHead : 'none yet'}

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
if (USED > 0) return usedUp(USED)

// Fetch once so the size check and both reviewers compare against the same base: a branch name means the commit the PR's own
// base repository (not origin, which may be a fork) advertises for exactly that branch now, passed as a SHA so no local branch or
// tag of the same name can shadow it. Only a branch that repository lacks falls back to a local revision, resolved to a SHA before
// anything can move it (fetches leave FETCH_HEAD alone); a failed lookup hands back. Only when git's own credentials fail does gh's
// login get one try, alone and scoped to that repository, so no other helper stores its token.
// The bot phase needs jq; a missing one must fail before any round is used.
// It also reads the rounds an earlier run recorded in the PR body; the highest count anywhere wins, so a stray or legacy line cannot lower it.
// A failure here returns before the body is written, so it cannot overwrite a saved count.
const fetched = await sh('fetch base', `command -v jq > /dev/null || { echo 'jq is not installed'; exit 1; }; cd ${WTQ} && function git_gh { git -c credential.helper= -c "credential.$U.helper=!gh auth git-credential" "$@"; } && u="$(gh pr view ${q(PR)} --json url -q .url)" && U="\${u%/pull/*}" && git fetch -q --no-write-fetch-head origin && B=${q(BASE_ARG)} && n=git && { r="$(git ls-remote "$U" "refs/heads/$B")" || { n=git_gh; r="$($n ls-remote "$U" "refs/heads/$B")"; }; } && h="$(R="refs/heads/$B" awk '$2 == ENVIRON["R"] { print $1 }' <<<"$r")" && if [ -n "$h" ]; then $n fetch -q --no-write-fetch-head --no-recurse-submodules "$U" "$h" && echo "BASE=$h"; elif git show-ref -q --verify "refs/heads/$B" || ! l="$(git rev-parse -q --verify "$B^{commit}")"; then echo "base $B is not a branch on $U"; exit 1; else echo "BASE=$l"; fi && b="$(gh pr view ${q(PR)} --json body -q .body)" && b="\${b//$'\\r'/}" && echo "USED=$(sed -n 's/^Rounds used: \\([0-9]*\\) of .*/\\1/p' <<<"$b" | sort -n | tail -1)"`, 'Review').catch((e) => ({ exitCode: 1, output: String(e.message || e) }))
const BASE = fetched.output.match(/^BASE=(\S+)\s*$/m)?.[1]
if (fetched.exitCode !== 0 || !BASE) return { ready: false, roundsUsed: 0, handBack: `failed: fetch base failed\n${fetched.output.slice(-800)}` }
const prior = Number(fetched.output.match(/USED=(\d+)/)?.[1] || 0)
if (prior > 0) return usedUp(prior) // the earlier run's section stays as written

try {
  const rules = `You work in the worktree ${WT} (PR ${PR}). Follow ${RULES} and the delivery-loop skill (engineering-workflows). Never force-push, merge or push to the default branch. Commit and push normally. Before returning, run the gate and make it pass: ${GATE}.${NOTES}`

  // ---- Small and low-risk: no size check and one review round; the PR body records why.
  const smallCheck = async (when, phase) => {
    const c = await nonTestLines(`count lines${when}`, phase)
    const risk = c.lines <= SMALL_LINES ? must(await opus(`You judge one diff in fresh context, read-only: never edit, commit or push. The change is \`git -C ${WTQ} diff ${BASE}...HEAD\`.
risky=true if it changes state, concurrency, persistence, a protocol, security, data ownership or a public contract (an API, schema, CLI, config key or file format others rely on), adds or changes a dependency, copies or re-derives data another component already serves, or if you are unsure; reason: which, in a few words. Otherwise risky=false and reason "none". No other findings.`, `risk check${when}`, obj({ risky: bool, reason: str }), phase), 'risk check') : { risky: true, reason: `over ${SMALL_LINES}` }
    return { ...c, ...risk }
  }
  phase('Size check')
  const first = await smallCheck('', 'Size check')
  const before = first.lines, small = !first.risky
  history.push(small ? `Small change: ${said(first)}, low risk (${first.reason}); size check skipped, one review round` : `Not small: ${said(first)}, ${first.reason}`)

  // ---- Size check: blind to the design and the author's case. Runs once, before round 1; what it finds goes to the round-1 fixer.
  let at = first, est = null
  // Shown beside the size, never a gate; a placement hand-back shows it too.
  const B = A.budget, planned = [[B?.lines, 'lines'], [B?.files, 'files'], [B?.concepts, 'new concepts']].filter(([v]) => v != null).map(([v, u]) => `${v} ${u}`).join(', ')
  const budget = () => planned && history.push(`Budget: ${planned} planned; ${at.lines} lines, ${at.files} files at review${est ? `; size check's estimate ${est.smallestLines} lines` : ''}`)
  if (!A.skipSizeCheck && !small) {
    est = must(await opus(`You are a blind size reviewer in fresh context, read-only: never edit, commit or push. You see only the done lines and the diff; do not read the PR body, issue, commit messages or any design note.
Done lines:\n${DONE}
The change is \`git -C ${WTQ} diff ${BASE}...HEAD\` (${said(first)}). If the simplify-diff skill (engineering-workflows) is available, apply it.
First check placement: does another component in the workspace (another repo, service or API) already own or serve the data this change needs, so the done lines could be met there with much less? If so, elsewhere=true, where: that component and the change there, elsewhereLines: its size in the same units; otherwise elsewhere=false, where empty and elsewhereLines 0.
smallestLines: your estimate for the smallest correct version that meets every done line here, in added plus removed non-test lines. design: that version, concretely (what to delete, merge or replace).
cuts: each smaller removal that keeps every done line, including a new concept (state, lock, layer, option, dependency) no done line needs: file, title (what goes and what replaces it), scenario (which done line still holds, and the lines it saves). No bug or style findings.`, 'size check', SIZE, 'Size check'), 'size check')
    history.push(`Size check: ${before} lines, smallest ${est.smallestLines}${est.elsewhere ? `; elsewhere about ${est.elsewhereLines}: ${est.where}` : ''}`)
    // A much smaller home in another component is a placement decision for whoever owns the PR, not a rewrite here.
    if (est.elsewhere && est.elsewhereLines <= (before * 2) / 3) {
      budget()
      return result({ handBack: `belongs elsewhere (about ${est.elsewhereLines} lines against ${before}): ${est.where}` })
    }
    log(`size check: ${before} lines now, smallest correct about ${est.smallestLines}`)
    // The reviewer saw only the done lines; a cut keeps behavior, so its proof is the existing tests, not a new failing one.
    const cut = (f) => ({ ...f, severity: 'P2', title: `Needless complexity: ${f.title}`, scenario: `The blind size reviewer proposes: ${f.scenario}. Make it only if it gives up nothing these done lines (${oneLine(DONE)}) or the PR body's required items name (\`gh pr view ${PR}\`). Fixed means that complexity is gone and the existing tests pass; name them as the test.` })
    if (est.smallestLines <= (before * 2) / 3) {
      const h0 = await headSha('Size check')
      const rw = must(await opus(`${rules}
A blind size check puts a correct version at about ${est.smallestLines} non-test lines against ${before} now. Rewrite the change once to that design, keeping every done line:\n${DONE}\nDesign:\n${est.design}
The size reviewer saw only these done lines. Read the PR body (\`cd ${WTQ} && gh pr view ${PR}\`) and also keep everything its done lines or any list of required items name.
Keep the tests that check what you keep; delete code and tests for behavior nothing above needs. Return one disposition with id "size": fixed, or rejected with evidence naming the done line or required item the design drops.`, 'size rewrite', FIXED, 'Size check'), 'size rewrite')
      // An untouched head goes to round 1, whose gate decides readiness; a changed one must pass the gate now.
      const changed = (await pushedHead('size rewrite', 'Size check')) !== h0
      const why = rw.outcome === 'done' ? rw.dispositions.map((d) => `${d.action}: ${d.reason}`).join('; ') || 'no disposition' : `blocked: ${rw.reason}`
      history.push(`Size rewrite: ${why}`) // recorded before the gate, which may fail
      if (changed) {
        await gate('gate after size rewrite', 'Size check')
        at = await nonTestLines('count after rewrite', 'Size check')
        history.push(`After the rewrite: ${said(at)}`)
      }
      const took = changed && rw.outcome === 'done' && rw.dispositions.length === 1 && rw.dispositions[0].id === 'size' && rw.dispositions[0].action === 'fixed'
      // Anything short of one confirmed rewrite is judged in round 1: the proposal and each separate cut, like any finding.
      if (!took) carried = [cut({ file: 'whole diff', title: `about ${est.smallestLines} lines against ${before}`, scenario: `${est.design} [rewrite refused: ${why}]` }), ...est.cuts.map(cut)]
    } else carried = est.cuts.map(cut)
    carried = carried.map((f, i) => ({ ...f, id: `S${i + 1}` }))
  } else if (!small) history.push('Size check: skipped')
  budget()

  // ---- Review: round 1 the whole head, round 2 the fixes, round 3 verify only.
  phase('Review')
  const reviewFrom = history.length // the deep reviewer sees review rounds only, not the size check
  const codexReview = async (r, base) => {
    const run = await sh(`codex review r${r}`, `cd ${WTQ} && f="$(git rev-parse --absolute-git-dir)/codex-review-r${r}.md" && codex review --base ${base} -c model="gpt-6.2-sol" -c review_model="gpt-6.2-sol" -c model_reasoning_effort="high" < /dev/null > "$f" 2>&1; echo "EXIT=$?"; echo "FILE=$f"`, 'Review')
    const m = run.output.match(/EXIT=(\d+)\s+FILE=(.+)/)
    if (!m || m[1] !== '0') throw new Error(`codex review r${r} failed\n${run.output.slice(-800)}`)
    const out = must(await agent(`Read the file ${m[2].trim()}. It is a Codex code review; its final answer starts after the last line that is exactly "codex". complete=false if there is no such final answer or the run ended in an error. Otherwise convert each finding in the final answer verbatim: severity from its [P0]-[P3] tag, file path relative to ${WT}, line, title, and the full explanation as scenario. A final answer with no findings is complete with an empty list. Do not add, drop or judge findings.`, { label: `convert codex r${r}`, model: 'sonnet', effort: 'low', schema: CODEX, phase: 'Review' }), `convert codex r${r}`)
    if (!out.complete) throw new Error(`codex review r${r} produced no final answer; an empty run is not a clean review`)
    return out.findings
  }
  // Bare on purpose: no rules, focus list or builder narrative. Round 2+ adds only the review history, fix ids and rejections.
  const deepReview = async (r, base) => must(await opus(`Review PR ${PR} in ${WT}: \`git diff ${base}...HEAD\`. Read-only: never edit, commit or push.${r > 1 ? `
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
- fixed: real; fix it in scope with a test that fails on the old code (revert the fix, see the test fail, restore it); a "Needless complexity" fix keeps behavior, so name the existing tests that cover what it keeps instead. A P2 fix may only change, narrow or delete code.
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
For each id decide from the code at ${gatedHead} whether the finding is resolved. A "Needless complexity" finding keeps behavior: for it, "fixed" means that complexity is gone, nothing its scenario says to keep was dropped, and its named tests pass at ${gatedHead}; no old-code failure is expected. For "reverted", check the earlier fix named in causedBy is fully undone and the finding is gone. For any other "fixed", run its named test on both versions in a throwaway copy (\`git -C ${WTQ} worktree add --detach <tmp> ${gatedHead}\`; run the test; check out the non-test files from "before" and run it again; remove the copy); the old-code run must fail on an assertion about the reported behavior, not on build or setup. A P2 fix must only change, narrow or delete code: closed=false if it adds state, a timer, a flag, a lock or a layer. closed=false (with reason) also if unresolved, the test fails at ${gatedHead}, or a test was possible but none fails that way on the old code. Also read the lines each fix or revert changed: closed=false if they add a new P0/P1 bug (a realistic trigger and a material effect), with that bug as the reason; judge nothing else beyond the claim.${stale.length ? `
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

  while (roundsUsed < MAX_ROUNDS - 1) {
    const r = roundsUsed + 1
    const head = await headSha('Review')
    if (r > 1 && head === reviewedHead && !carried.length) break // the fixer changed nothing and nothing is open
    const base = r === 1 ? BASE : reviewedHead
    const [cx, dp] = await parallel([() => codexReview(r, base).catch((e) => ({ error: String(e.message || e) })), () => deepReview(r, base)])
    if (cx && cx.error) throw new Error(cx.error)
    const found = [
      ...carried.map((f) => ({ before: head, ...f })),
      ...must(cx, `codex r${r}`).map((f, i) => ({ ...f, id: `C${r}.${i + 1}`, before: head })),
      ...must(dp, `deep r${r}`).map((f, i) => ({ ...f, id: `D${r}.${i + 1}`, before: head })),
    ]
    // The round counts once both reviews of this head are in.
    roundsUsed = r
    reviewedHead = head
    const open = found.filter((f) => f.mustFix || f.severity !== 'P3')
    carried = open
    followUps.push(...found.filter((f) => !open.includes(f)).map(brief))
    history.push(`Round ${r} at ${head.slice(0, 12)}: Codex ${cx.length}, Opus ${dp.length}, ${open.length} to fix: ${found.map(brief).join('; ') || 'no findings'}`)
    log(`round ${r} on ${head}: ${open.length} to settle of ${found.length}`)
    if (!open.length) {
      if (r === 1) await gate('gate on the clean head', 'Review') // later clean heads were gated after their fixes
      break
    }

    const fx = await fixer(`fixer r${r}`, `Review round ${r} left these findings:`, open, 'Review')
    if (fx.handBack) return result(fx)
    const by = fx.by
    await gate(`gate r${r}`, 'Review')

    const reopened = triage(open, by)
    // A small change keeps its one round only while the fixed head still qualifies, and only when a claimed fix gives
    // the closure check a reason to read the new commit; otherwise round 2 reviews the fixes.
    const unread = small && r === 1 && gatedHead !== head && !open.some((f) => by.get(f.id).action === 'fixed')
    if (unread) history.push('Round 1 fixer committed without claiming a fix; round 2 reviews that commit')
    const still = small && r === 1 && !unread && (gatedHead === head ? first : await smallCheck(' after r1', 'Review'))
    if (still?.risky) history.push(`No longer small after round 1 fixes: ${said(still)}, ${still.reason}`)
    const last = r === MAX_ROUNDS - 1 || (still && !still.risky)
    carried = [...open, ...reopened] // what a failed check below hands back
    carried = [...(await verify(r, open, by, last ? reopened : [])), ...(last ? [] : reopened)]
    history.push(`Round ${r} settled: carried ${carried.map((f) => f.id).join(', ') || 'none'}`)
    if (last) {
      // The closure check above verifies the last fixes and judges every other open finding at the gated commit; round 3, or uncounted for a small change.
      const counted = r === MAX_ROUNDS - 1
      if (counted) roundsUsed = MAX_ROUNDS
      reviewedHead = gatedHead
      history.push(`${counted ? 'Round 3 (verify only)' : 'Verify (not counted)'} at ${reviewedHead.slice(0, 12)}: ${carried.map(brief).join('; ') || 'nothing open'}`)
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
