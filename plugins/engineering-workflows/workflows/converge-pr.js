export const meta = {
  name: 'converge-pr',
  description: 'Blind size check, then at most 3 review rounds (Codex Sol + Opus) with a fresh fixer, closure checks and arbiters, on one open PR branch',
  whenToUse: 'Take a built PR branch to ready under the delivery-loop rules. args: {wt, base, pr, gate, done, budget? ({lines?, files?, concepts?}, set before code; shown against the actual size, never a gate), rules?, notes? (builder context, not decisions), roundsUsed?, skipSizeCheck?, replyBots? (true only where the repo rules allow PR replies)}. Non-test lines count added, deleted and moved apart, with the files changed; tests, fixtures, snapshots, lockfiles and generated files are left out by path. A refused size rewrite and smaller cuts go to round 1 as P2 findings; only a much smaller home elsewhere hands back. A change of at most 50 non-test lines that Codex judges low-risk gets only the Codex review, one round and an uncounted check of its fixes. Every ending after the start-up checks writes a Review section (size check, rounds, fixed, remaining, not counted, bots, rounds used, clean head) into the PR body between converge-pr:review markers and returns it as review. It also returns a ready-to-paste handoff with reviewer status and a findings table; include that handoff in the final response; a failed write hands back, and the caller saves review in the body. One run per PR: a PR whose body or roundsUsed arg shows rounds used, or a failed start-up (fetch, jq), is handed back with the body untouched, so a saved count is never overwritten. Needs node, codex, gh, jq and the hashim-workflows marketplace checkout.',
  phases: [
    { title: 'Size check', detail: 'a fresh reviewer sees only the done lines and the diff; one rewrite if the smallest version is 2/3 or less; a refusal and smaller cuts go to round 1 as P2 findings' },
    { title: 'Review', detail: 'round 1 the whole head, round 2 the fixes, round 3 verify only; fresh fixer, closure checks, arbiters' },
    { title: 'Bots', detail: 'read the review bots once on the final head; fix (P2 only), reject or list each open bot thread, and hand back a P0/P1; reply and resolve it when replyBots is set' },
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
// The same script a small change's session runs; it ships in the marketplace checkout, beside this plugin.
const host = typeof codexHost === 'undefined' ? null : codexHost
const DEEP = host ? host.deep : 'Opus'
const REVIEWER = host ? `${q(host.reviewer)} --opus-first` : '"$HOME/.claude/plugins/marketplaces/hashim-workflows/scripts/codex-review.js"'

const str = { type: 'string' }, num = { type: 'number' }, bool = { type: 'boolean' }
const obj = (properties, required = Object.keys(properties)) => ({ type: 'object', properties, required })
const arr = (items) => ({ type: 'array', items })
const FINDING = obj({ correctness: bool, severity: { type: 'string', enum: ['P0', 'P1', 'P2', 'P3'] }, file: str, line: num, title: str, scenario: str, causedBy: str }, ['correctness', 'severity', 'file', 'title', 'scenario'])
const FINDINGS = obj({ findings: arr(FINDING) })
const SH = obj({ exitCode: num, output: str })
const SIZE = obj({ smallestLines: num, design: str, elsewhere: bool, where: str, elsewhereLines: num, cuts: arr(obj({ file: str, title: str, scenario: str })) })
const FIXED = obj({
  outcome: { type: 'string', enum: ['done', 'blocked'] }, reason: str, head: str,
  dispositions: arr(obj({ id: str, correctness: bool, action: { type: 'string', enum: ['fixed', 'reverted', 'rejected', 'follow-up'] }, reason: str, test: str, causedBy: str }, ['id', 'correctness', 'action', 'reason'])),
}, ['outcome', 'reason', 'head', 'dispositions'])
const VERDICT = obj({ verdict: { type: 'string', enum: ['finding-stands', 'rejection-valid'] }, reason: str })
const CLOSURE = obj({ results: arr(obj({ id: str, closed: bool, reason: str })) })

const mandatory = (f) => f.correctness || f.mustFix || f.severity <= 'P1'
const brief = (f) => `${f.id} ${f.severity} ${f.file}${f.line ? `:${f.line}` : ''}: ${f.correctness ? '[correctness] ' : ''}${f.title}`
// A subagent's prompt cache lasts 5 minutes, so a longer foreground wait pays for the whole context again.
const WAITS = 'Limit each foreground wait to 4 minutes (Bash timeout 240000 ms for foreground calls only). Start anything that may take longer, such as the gate, once in the background without a 4-minute cap, then check on that same job in bounded 3–4 minute intervals (no rapid polling or sleep loops) until it finishes. Confirm its final exit status, never restart it merely because a wait expired, and never return while a job you still need is running.'
const opus = (prompt, label, schema, phase) => agent(host ? prompt : `${prompt}\n${WAITS}`, { label, model: 'opus', effort: 'high', schema, phase })
const oneLine = (s) => String(s || '').replace(/\s+/g, ' ').trim()
const bullets = (xs, none = 'None.') => xs.map((x) => `- ${x}`).join('\n') || none
const must = (v, what) => { if (v == null) throw new Error(`${what} returned nothing`); return v }
// Runs thunks together and rethrows the first failure, which parallel() would turn into null. The message is taken
// inside the thunk: an Error that crosses parallel() can come back as a plain object.
const all = async (...fns) => {
  const rs = await parallel(fns.map((f) => () => f().then((v) => ({ v }), (e) => ({ m: String(e?.message || (typeof e === 'object' ? JSON.stringify(e) : e)) }))))
  for (const r of rs) if (!r || 'm' in r) throw new Error(r ? r.m : 'a parallel step returned nothing')
  return rs.map((r) => r.v)
}

async function sh(label, cmd, phase) {
  if (host?.sh) return must(await host.sh(label, cmd, phase), label)
  return must(await agent(`You run one step of a scripted workflow. Do exactly this and nothing else; never fix or interpret anything.
Run this command with the Bash tool and a 600000 ms timeout:
${cmd}
Exit 75 means it is still running: run the same command again until it exits with another code. Never retry any other exit.
Return its exit code and the last 6000 characters of its output.`, { label, model: 'sonnet', effort: 'low', schema: SH, phase }), label)
}
// A shell step's output is cut to its last 6000 characters, so a step prints the first PAGE entries of a list and the rest
// are read PAGE at a time.
const PAGE = 10
async function readAll(label, file, list, firstLines, n, fields, phase) {
  const xs = firstLines.filter((l) => l.startsWith('{')).map((l) => JSON.parse(l))
  for (let i = PAGE; i < n; i += PAGE) {
    const b = await sh(`${label} ${i / PAGE + 1}`, `jq -c '${list}[${i}:${i + PAGE}][] | ${fields}' ${q(file)}`, phase)
    xs.push(...b.output.split('\n').filter((l) => l.startsWith('{')).map((l) => JSON.parse(l)))
  }
  if (xs.length !== n) throw new Error(`${label}: read ${xs.length} of ${n}`)
  return xs
}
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
// Fixed patterns, not a model's choice, decide what is not counted: tests, fixtures, snapshots, lockfiles, generated files.
const SKIP = ['test', 'tests', '__tests__', 'testdata', 'fixtures', '__snapshots__', 'generated'].map((d) => `**/${d}/**`).concat(
  ['*_test.*', '*.test.*', '*.spec.*', 'test_*.py', '*Test.*', '*Tests.*', '*.snap', '*.lock', '*.lockb', 'package-lock.json', 'pnpm-lock.yaml', 'go.sum', '*.pb.go', '*_pb2.py', '*.gen.*', '*.generated.*', '*_generated.*', '*.min.js'].map((f) => `**/${f}`))
// Prints COUNT=<added> <deleted> <moved> <files>. --no-renames counts both sides of a rename apart, so a renamed line is moved, not added.
const countCmd = (base) => {
  const paths = `${base}...HEAD -- . ${SKIP.map((p) => q(`:(exclude,glob)${p}`)).join(' ')}`
  return `c="$(git -c core.quotePath=false diff --no-renames --no-color --no-ext-diff --full-index -U0 --inter-hunk-context=0 ${paths} | awk ${q(MOVED)})" && n="$(git -c core.quotePath=false diff -M --name-only ${paths} | awk 'END { print NR }')" && echo "COUNT=$c $n"`
}
const counted = (out, label) => {
  const m = out.match(/^COUNT=(\d+) (\d+) (\d+) (\d+)\s*$/m)
  if (!m) throw new Error(`${label}: no line count\n${out.slice(-800)}`)
  const [added, deleted, moved, files] = m.slice(1).map(Number)
  return { lines: added + deleted, added, deleted, moved, files }
}
const said = (c) => `${c.lines} non-test lines (${c.added} added, ${c.deleted} deleted, ${c.moved} moved; ${c.files} files)`

let roundsUsed = 0, reviewedHead = null, carried = []
let gatedHead = null // readiness holds only for the commit the last gate passed on: round 1's own, or a fixer's
const fixed = [], rejected = [], followUps = [], history = [], bots = []
const reviews = [], deepReviews = [], reported = new Map(), decisions = new Map()
const remember = (findings) => findings.forEach((f) => { if (!reported.has(f.id)) reported.set(f.id, f) })
const decide = (f, status, verdict) => decisions.set(f.id, { status, verdict })
const cell = (value) => oneLine(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\|/g, '&#124;').replace(/`/g, '&#96;')
const findingKey = (f) => JSON.stringify([f.file, f.line || 0, oneLine(f.title)])
const unrecorded = () => [...reviews, ...deepReviews].flatMap((v, at) =>
  v.recorded ? [] : v.findings.map((f, i) => ({ ...f, id: `unsettled-${at + 1}.${i + 1}` })))
function handoff(r, commits) {
  remember(unrecorded())
  remember(carried)
  const open = new Map(carried.map((f) => [f.id, f]))
  const grouped = new Map()
  for (const f of reported.values()) {
    const key = findingKey(f)
    if (!grouped.has(key)) grouped.set(key, [])
    grouped.get(key).push(f)
  }
  const rows = [...grouped.values()].map((group) => {
    const pending = group.findLast((f) => open.has(f.id))
    const f = pending || group.at(-1)
    const decision = decisions.get(f.id)
    const status = pending ? (decision?.status === 'Fix undone' ? 'Fix undone' : 'Open') : decision?.status || 'Open'
    const verdict = status === 'Open' && decision?.status !== status ? 'Still unresolved.' : decision?.verdict || 'Still unresolved.'
    const repeat = group.length > 1 ? ' (reported twice or more)' : ''
    const location = f.file ? ` (${f.file}${f.line ? `:${f.line}` : ''})` : ''
    return `| ${cell(`${f.severity} ${f.title}${location}`)} | ${status}${repeat} | ${cell(verdict)} |`
  })
  const whole = reviews.findLast((v) => !v.since)
  const partial = reviews.findLast((v) => v.since)
  const deepWhole = deepReviews.findLast((v) => !v.since)
  const deepPartial = deepReviews.findLast((v) => v.since)
  const describe = (v) => `${cell(v.reviewer)}${v.head ? ` at \`${v.head}\`` : ' on a head the workflow did not confirm'}, ${v.count} finding(s)`
  const reviewStatus = [
    whole ? `Last whole-PR review: ${describe(whole)}.` : 'No whole-PR review completed by this run.',
    ...(partial && (!whole || reviews.indexOf(partial) > reviews.indexOf(whole)) ? [`Last partial review: ${describe(partial)} on the changes since \`${partial.since}\`, ${partial.repeats} repeated.`] : []),
    ...(deepWhole ? [`Last whole-PR deep review: ${describe(deepWhole)}.`] : []),
    ...(deepPartial && (!deepWhole || deepReviews.indexOf(deepPartial) > deepReviews.indexOf(deepWhole)) ? [`Last partial deep review: ${describe(deepPartial)} on the changes since \`${deepPartial.since}\`.`] : []),
    ...(r.movedHead ? [`The PR moved to \`${r.movedHead}\`. Fetch and verify that head before reporting its commits.`] : []),
    ...(r.reviewedHead ? [`Workflow reviewed head: \`${r.reviewedHead}\` after ${r.roundsUsed} round(s).`] : []),
    ...commits.map(({ head, subject }) => {
      const reviewed = reviews.findLast((v) => v.head === head)
      const check = reviewed ? reviewed.reviewer : head === r.reviewedHead && r.ready ? 'workflow closure checks' : 'review coverage not recorded here'
      return `\`${head}\` ${cell(subject)}. Review: ${cell(check)}.`
    }),
  ]
  const table = rows.length ? ['| Finding | Status | Was it right? |', '| --- | --- | --- |', ...rows].join('\n') : 'No findings recorded.'
  return `**Independent reviewer status**\n\n${bullets(reviewStatus)}\n\n${table}\n\n${r.ready ? 'The workflow finished review. Check remaining gates before calling the PR ready to merge.' : cell(r.handBack.split('\n')[0])}`
}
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
// Replaces the marked section of the PR body, or appends it once. With head, writes only while the PR is at that head,
// and reports a move during the write so the caller rewrites it as not ready.
// A failed write is reported, never thrown.
async function writeBody(text, head) {
  const since = reviews.findLast((v) => !v.since)?.head
  const cmd = `set -o pipefail; cd ${WTQ} && ${head ? `p="$(gh pr view ${q(PR)} --json headRefOid -q .headRefOid)" && { [ "$p" = ${head} ] || { echo "MOVED=$p"; exit 3; }; } && ` : ''}g="$(git rev-parse --absolute-git-dir)" && s="$g/converge-review.md" && o="$g/converge-body.md" && printf '%s\\n' ${q(text)} > "$s" && gh pr view ${q(PR)} --json body -q .body | tr -d '\\r' > "$o" && if grep -qx '${START}' "$o" && grep -qx '${END}' "$o"; then awk -v s="$s" '$0 == "${START}" { while ((getline l < s) > 0) print l; skip = 1; next } $0 == "${END}" { skip = 0; next } !skip' "$o"; else cat "$o"; printf '\\n'; cat "$s"; fi > "$o.new" && gh pr edit ${q(PR)} --body-file "$o.new" > /dev/null${head ? ` && p="$(gh pr view ${q(PR)} --json headRefOid -q .headRefOid)" && { [ "$p" = ${head} ] || { echo "MOVED=$p"; exit 3; }; }` : ''}${since ? ` && { git log --reverse --format="COMMIT=%H %s" ${since}..HEAD 2>/dev/null || :; }` : ''} && echo WROTE`
  try {
    const w = await sh('write PR body', cmd, 'Bots')
    return { ok: w.exitCode === 0 && /WROTE/.test(w.output), moved: w.output.match(/^MOVED=(\w+)\s*$/m)?.[1], commits: [...w.output.matchAll(/^COMMIT=([0-9a-f]{40}) (.*)$/gm)].map(([, head, subject]) => ({ head, subject })) }
  } catch { return { ok: false } }
}
const result = async (extra) => {
  if (extra.handBack) {
    const pending = unrecorded().filter(mandatory)
    if (pending.length && !roundsUsed) {
      risks.forEach((f, i) => {
        if (!carried.some((report) => report.id === `R${i + 1}`)) {
          carried.push({ ...f, id: `R${i + 1}`, correctness: true, scenario: 'Verify the saved report.' })
        }
      })
    }
    carried.push(...pending)
  }
  const r = { ready: false, roundsUsed, reviewedHead, open: carried.map(({ id, severity, correctness, file, line, title, scenario }) => ({ id, severity, correctness, file, line, title, scenario })), fixed: fixed.map((f) => `${brief(f)} (test: ${f.test})`), rejected, followUps, history, bots, ...extra }
  r.review = section(r)
  // A failed first review before any findings are collected must leave the prior review section intact for the next run.
  if (!roundsUsed && risks.length && !carried.length && String(r.handBack || '').startsWith('failed:')) return { ...r, bodyWritten: false, handoff: handoff(r, []) }
  let w = await writeBody(r.review, r.ready && r.reviewedHead)
  if (w.moved) {
    Object.assign(r, { ready: false, movedHead: w.moved, handBack: `the PR head moved to ${w.moved} after the review of ${r.reviewedHead}` })
    r.review = section(r)
    w = await writeBody(r.review)
  }
  r.bodyWritten = w.ok
  // Without the saved count a later run would start the rounds over.
  if (!r.bodyWritten) Object.assign(r, { ready: false, handBack: `the PR body was not updated; save the returned review in it before any rerun${r.handBack ? `. ${r.handBack}` : ''}` })
  return { ...r, handoff: handoff(r, r.movedHead ? [] : w.commits || []) }
}
if (USED > 0) return usedUp(USED)

// Fetch once so the size check and both reviewers compare against the same base: a branch name means the commit the PR's own
// base repository (not origin, which may be a fork) advertises for exactly that branch now, passed as a SHA so no local branch or
// tag of the same name can shadow it. Only a branch that repository lacks falls back to a local revision, resolved to a SHA before
// anything can move it (fetches leave FETCH_HEAD alone); a failed lookup hands back. Only when git's own credentials fail does gh's
// login get one try, alone and scoped to that repository, so no other helper stores its token.
// The bot phase needs jq; a missing one must fail before any round is used.
// It also reads the rounds an earlier run recorded in the PR body; the highest count anywhere wins, so a stray or legacy line cannot lower it.
// A failure here returns before the body is written, so it cannot overwrite a saved count. The same step counts the lines.
const fetched = await sh('fetch base', `command -v jq > /dev/null || { echo 'jq is not installed'; exit 1; }; set -o pipefail; cd ${WTQ} && find "$(git rev-parse --absolute-git-dir)" -maxdepth 1 -name 'converge-gate-*.ok' -delete && function git_gh { git -c credential.helper= -c "credential.$U.helper=!gh auth git-credential" "$@"; } && u="$(gh pr view ${q(PR)} --json url -q .url)" && U="\${u%/pull/*}" && git fetch -q --no-write-fetch-head origin && B=${q(BASE_ARG)} && n=git && { r="$(git ls-remote "$U" "refs/heads/$B")" || { n=git_gh; r="$($n ls-remote "$U" "refs/heads/$B")"; }; } && h="$(R="refs/heads/$B" awk '$2 == ENVIRON["R"] { print $1 }' <<<"$r")" && if [ -n "$h" ]; then $n fetch -q --no-write-fetch-head --no-recurse-submodules "$U" "$h" && x="$h"; elif git show-ref -q --verify "refs/heads/$B" || ! x="$(git rev-parse -q --verify "$B^{commit}")"; then echo "base $B is not a branch on $U"; exit 1; fi && echo "BASE=$x" && b="$(gh pr view ${q(PR)} --json body -q .body)" && b="\${b//$'\\r'/}" && echo "USED=$(sed -n 's/^Rounds used: \\([0-9]*\\) of .*/\\1/p' <<<"$b" | sort -n | tail -1)" && awk '$0 == "${START}" { inside = 1; rem = 0; next } $0 == "${END}" { inside = 0; rem = 0; next } !inside { next } $0 == "**Remaining, not fixed here:**" { rem = 1; next } /^\\*\\*/ { rem = 0; next } index($0, "] [correctness] ") || (rem && index($0, ": [correctness] ")) { print "PRIOR=" $0 }' <<<"$b" && ${countCmd('"$x"')}`, 'Review').catch((e) => ({ exitCode: 1, output: String(e.message || e) }))
const BASE = fetched.output.match(/^BASE=([0-9a-f]{40})\s*$/m)?.[1]
const first = fetched.exitCode === 0 && BASE && /^COUNT=/m.test(fetched.output) ? counted(fetched.output, 'fetch base') : null
if (!first) return { ready: false, roundsUsed: 0, handBack: `failed: fetch base failed\n${fetched.output.slice(-800)}` }
const prior = Number(fetched.output.match(/USED=(\d+)/)?.[1] || 0)
if (prior > 0) return usedUp(prior) // the earlier run's section stays as written
// Carry unresolved correctness reports from a standalone review or an earlier zero-round workflow handoff.
const risks = fetched.output.split('\n').flatMap((l) => {
  const s = l.match(/^PRIOR=- \[(P[0-3])\] \[correctness\] (.+)$/)
  if (s) return [{ severity: s[1], file: 'prior review', title: s[2] }]
  const w = l.match(/^PRIOR=- \S+ (P[0-3]) (.+?): \[correctness\] (.+)$/)
  return w ? [{ severity: w[1], file: w[2], title: w[2] === 'prior review' || w[3].endsWith(` (${w[2]})`) ? w[3] : `${w[3]} (${w[2]})` }] : []
})

try {
  const rules = `You work in the worktree ${WT} (PR ${PR}). Follow ${RULES} and the delivery-loop skill (engineering-workflows). Never force-push, merge or push to the default branch. Commit and push normally. Before returning, run the gate and make it pass: ${GATE}. Return head: the full SHA of HEAD once your commits are pushed, or of the unchanged HEAD.${NOTES}`

  // The gate runs once per commit (a pass leaves a marker for that SHA), first in every Codex step and in a gate step for
  // a head no Codex step reviews next. It needs a clean checkout, so it tests the commit it names.
  const gated = async (label, tail, phase = 'Review') => {
    const r = await sh(label, `set -o pipefail; t0="$(date +%s)" && cd ${WTQ} && g="$(git rev-parse --absolute-git-dir)" && h="$(git rev-parse HEAD)" && { test -z "$(git status --porcelain)" || { echo 'uncommitted changes'; exit 1; }; } && ok="$g/converge-gate-$h.ok" && { [ -f "$ok" ] || { ( ${GATE}
) > "$g/converge-gate.log" 2>&1 && touch "$ok"; } || { echo "GATE FAILED: $g/converge-gate.log"; tail -c 3000 "$g/converge-gate.log"; exit 1; }; } && echo "GATED=$h" && ${tail}`, phase)
    if (r.exitCode !== 0) throw new Error(`${label} failed (exit ${r.exitCode})${/GATE FAILED/.test(r.output) ? ': gate failed' : ''}\n${r.output.slice(-1500)}`)
    return r.output
  }
  const gate = async (label, { count, phase } = {}) => {
    const out = await gated(label, count ? countCmd(BASE) : 'true', phase)
    const h = out.match(/^GATED=([0-9a-f]{40})\s*$/m)?.[1]
    if (h !== gatedHead) throw new Error(`${label} ran on ${h}, not the fixer's head ${gatedHead}`)
    return count ? counted(out, label) : null
  }
  // The review waits what is left of 540 s after the gate, under the 600 s Bash timeout; exit 75 reruns the step, and the gate's marker skips it.
  // A finding's full text stays in the step's file; the step prints a short form of the first PAGE, then the header, which the
  // tail kept by the step's output limit always holds.
  const codex = async (label, { since, count } = {}) => {
    const f = `"$g/converge-${label.replace(/\W+/g, '-')}.json"`
    const fields = '{severity, correctness, file, line, title: .title[:120]}'
    const out = await gated(label, `${count ? `${countCmd(BASE)} && ` : ''}w=$((540 - $(date +%s) + t0)) && { [ $w -gt 0 ] || w=0; } && node ${REVIEWER} ${BASE} --wait $w${since ? ` --since ${since}` : ''} > ${f} && jq -c --arg f ${f} '(.findings[:${PAGE}][] | ${fields}), {head, reviewer, risky, risk: .risk[:200], out: $f, n: (.findings | length)}' ${f}`)
    const lines = out.split('\n'), i = lines.findLastIndex((l) => l.startsWith('{"head"'))
    const v = i >= 0 && JSON.parse(lines[i])
    if (!v || !/^[0-9a-f]{40}$/.test(v.head) || !(v.n >= 0)) throw new Error(`${label} printed no review\n${out.slice(-800)}`)
    const g = out.match(/^GATED=([0-9a-f]{40})\s*$/m)?.[1]
    if (g !== v.head) throw new Error(`${label} reviewed ${v.head}, but the gate passed on ${g}`)
    const findings = await readAll(`read ${label} findings`, v.out, '.findings', lines.slice(0, i), v.n, fields, 'Review')
    const earlier = new Set(reviews.flatMap((r) => r.keys))
    const keys = findings.map(findingKey)
    reviews.push({ head: v.head, since, reviewer: v.reviewer, count: findings.length, findings, keys, repeats: keys.filter((key) => earlier.has(key)).length })
    return { ...v, findings, count: count ? counted(out, label) : null }
  }
  const sizeCheck = async () => must(await opus(`You are a blind size reviewer in fresh context, read-only: never edit, commit or push. You see only the done lines and the diff; do not read the PR body, issue, commit messages or any design note.
Done lines:\n${DONE}
The change is \`git -C ${WTQ} diff ${BASE}...HEAD\` (${said(first)}). If the simplify-diff skill (engineering-workflows) is available, apply it.
First check placement: does another component in the workspace (another repo, service or API) already own or serve the data this change needs, so the done lines could be met there with much less? If so, elsewhere=true, where: that component and the change there, elsewhereLines: its size in the same units; otherwise elsewhere=false, where empty and elsewhereLines 0.
smallestLines: your estimate for the smallest correct version that meets every done line here, in added plus removed non-test lines. design: that version, concretely (what to delete, merge or replace).
cuts: each smaller removal that keeps every done line, including a new concept (state, lock, layer, option, dependency) no done line needs: file, title (what goes and what replaces it), scenario (which done line still holds, and the lines it saves). No bug or style findings.`, 'size check', SIZE, 'Size check'), 'size check')
  // Bare on purpose: no rules, focus list or builder narrative. Round 2+ adds only the review history, fix ids and rejections.
  const deepReview = async (r, base, fixIds = []) => {
    const findings = must(await opus(`Review PR ${PR} in ${WT}: \`git diff ${base}...HEAD\`. Read-only: never edit, commit or push.${r > 1 ? `
${base === BASE ? 'This PR outgrew the small-change limit in round 1; review the whole diff.' : `That diff is the fixes since the last round; read \`git diff ${BASE}...HEAD\` for context.`} If a finding is caused by one of these fixes, set causedBy to its id: ${fixIds.join(', ') || 'none'}
Earlier rounds:\n${history.slice(reviewFrom).join('\n')}\nRejected so far, with the reason:\n${rejected.join('\n') || 'none'}\nRaise a rejected finding again only with new evidence.` : ''}
Set correctness independently of priority. Mark it true for a new or newly reachable behavior risk, including reliance on an unproved invariant. Fit the caller, assumption and effect in a public title of at most 120 characters. False for style and unrelated pre-existing issues.
For public APIs consider any caller the contract allows. For reused storage check who owns adjacent data, how long results stay valid and whether two live results can overlap. Spare capacity and one current caller do not prove ownership.
A finding needs a realistic trigger (who or what hits it) and a material effect. A problem the base already has counts only if this diff copies it or newly reaches it; otherwise report it as P3 titled "Pre-existing: ...". Severity: P0/P1 a real bug or security gap; P2 a concrete correctness, test or design problem; P3 a nit. An empty list is valid.`, `deep review r${r}`, FINDINGS, 'Review'), `deep review r${r}`).findings
    deepReviews.push({ since: base === BASE ? undefined : base, reviewer: DEEP, count: findings.length, findings })
    return findings
  }

  // ---- Round 1's reviews. The independent reviewer judges risk and reviews small, low-risk changes alone.
  // A bigger one starts the size check and both reviews together; a size rewrite reviews its new head again.
  let cx, dp = [], est = null, at = first, small = false, reviewFrom = 0
  function reports(r) {
    if ([...cx.findings, ...dp].some((f) => typeof f.correctness !== 'boolean')) throw new Error('missing correctness classification: update the review script')
    const head = cx.head
    const sources = [[reviews.findLast((v) => v.findings === cx.findings), cx.findings, 'C'],
      [deepReviews.findLast((v) => v.findings === dp), dp, 'D']]
    const entries = sources.flatMap(([review, findings, prefix]) => {
      if (review) {
        review.head = head
        for (const id of review.ids || []) reported.delete(id)
        review.recorded = true
        review.ids = findings.map((_, i) => `${prefix}${r}.${i + 1}`)
      }
      return findings.map((f, i) => ({
        ...f, id: `${prefix}${r}.${i + 1}`, before: head,
        ...(prefix === 'C' ? { scenario: `The full finding is .findings[${i}] in ${cx.out}` } : {}),
      }))
    })
    remember(entries)
    return entries
  }
  const before = first.lines
  if (before <= SMALL_LINES) {
    cx = await codex('codex r1')
    small = cx.risky === false && !risks.length
    history.push(small ? `Small change: ${said(first)}, low risk (${cx.risk}); size check skipped, ${cx.reviewer} review only, one round` : `Not small: ${said(first)}, ${cx.risky === false ? 'prior correctness finding' : (cx.risk || 'risk unknown')}`)
    if (!small) [est, dp] = await all(async () => A.skipSizeCheck ? null : sizeCheck(), () => deepReview(1, BASE))
  } else {
    history.push(`Not small: ${said(first)}, over ${SMALL_LINES}`)
    ;[cx, est, dp] = await all(() => codex('codex r1'), async () => A.skipSizeCheck ? null : sizeCheck(), () => deepReview(1, BASE))
  }
  gatedHead = cx.head

  // ---- Size check: blind to the design and the author's case; what it finds goes to the round-1 fixer.
  // Shown beside the size, never a gate; a placement hand-back shows it too.
  const B = A.budget, planned = [[B?.lines, 'lines'], [B?.files, 'files'], [B?.concepts, 'new concepts']].filter(([v]) => v != null).map(([v, u]) => `${v} ${u}`).join(', ')
  const budget = () => planned && history.push(`Budget: ${planned} planned; ${at.lines} lines, ${at.files} files at review${est ? `; size check's estimate ${est.smallestLines} lines` : ''}`)
  const priorRisks = () => risks.filter(({ title }) => {
    const norm = oneLine(title)
    return !(cx?.findings || []).some((f) => {
      if (!f.correctness) return false
      const loc = ` (${f.file}${f.line ? `:${f.line}` : ''})`
      return norm === oneLine(`${f.title}${loc}`) || (norm.endsWith(loc) && norm.startsWith(oneLine(f.title)))
    })
  }).map((r, i) => ({ id: `R${i + 1}`, severity: r.severity, correctness: true, file: r.file, title: r.title, scenario: 'Verify this earlier report against the current diff.' }))
  if (est) {
    const proposals = []
    history.push(`Size check: ${before} lines, smallest ${est.smallestLines}${est.elsewhere ? `; elsewhere about ${est.elsewhereLines}: ${est.where}` : ''}`)
    // A much smaller home in another component is a placement decision for whoever owns the PR, not a rewrite here.
    if (est.elsewhere && est.elsewhereLines <= (before * 2) / 3) {
      carried = [...reports('1a').filter(mandatory), ...priorRisks()]
      budget()
      return result({ handBack: `belongs elsewhere (about ${est.elsewhereLines} lines against ${before}): ${est.where}` })
    }
    log(`size check: ${before} lines now, smallest correct about ${est.smallestLines}`)
    // The reviewer saw only the done lines; a cut keeps behavior, so its proof is the existing tests, not a new failing one.
    const cut = (f) => ({ ...f, severity: 'P2', title: `Needless complexity: ${f.title}`, scenario: `The blind size reviewer proposes: ${f.scenario}. Make it only if it gives up nothing these done lines (${oneLine(DONE)}) or the PR body's required items name (\`gh pr view ${PR}\`). Fixed means that complexity is gone and the existing tests pass; name them as the test.` })
    // An estimate that is not smaller, or a diff with no non-test lines, has nothing to cut.
    if (before > 0 && est.smallestLines < before && est.smallestLines <= (before * 2) / 3) {
      // Preserve pre-rewrite correctness findings even if the rewriter or post-rewrite review fails.
      carried = [...reports('1a').filter(mandatory), ...priorRisks()]
      const rw = must(await opus(`${rules}
A blind size check puts a correct version at about ${est.smallestLines} non-test lines against ${before} now. Rewrite the change once to that design, keeping every done line:\n${DONE}\nDesign:\n${est.design}
The size reviewer saw only these done lines. Read the PR body (\`cd ${WTQ} && gh pr view ${PR}\`) and also keep everything its done lines or any list of required items name.
Keep the tests that check what you keep; delete code and tests for behavior nothing above needs. Return one disposition with id "size" and correctness false for this size proposal: fixed, or rejected with evidence naming the done line or required item the design drops.`, 'size rewrite', FIXED, 'Size check'), 'size rewrite')
      const why = rw.outcome === 'done' ? rw.dispositions.map((d) => `${d.action}: ${d.reason}`).join('; ') || 'no disposition' : `blocked: ${rw.reason}`
      history.push(`Size rewrite: ${why}`) // recorded before the reviews of the new head, which may fail
      // The rewriter's head is a claim; the Codex step's is what HEAD is.
      const h0 = cx.head
      if (rw.head !== h0) {
        ;[cx, dp] = await all(() => codex('codex r1 after rewrite', { count: true }), () => deepReview(1, BASE))
      }
      const changed = cx.head !== h0
      if (changed) {
        for (const f of reported.values()) {
          if (f.before === h0 && !mandatory(f)) decide(f, 'Follow-up', 'Reported before the size rewrite. No decision on the rewritten head.')
        }
        gatedHead = cx.head
        at = cx.count
        history.push(`After the rewrite: ${said(at)}`)
        carried = carried.filter((f) => !f.id.startsWith('R'))
      } else if (rw.head === h0) carried = []
      const took = changed && rw.outcome === 'done' && rw.dispositions.length === 1 && rw.dispositions[0].id === 'size' && rw.dispositions[0].action === 'fixed'
      // Anything short of one confirmed rewrite is judged in round 1: the proposal and each separate cut, like any finding.
      if (!took) proposals.push(cut({ file: 'whole diff', title: `about ${est.smallestLines} lines against ${before}`, scenario: `${est.design} [rewrite refused: ${why}]` }), ...est.cuts.map(cut))
    } else if (before > 0 && est.smallestLines < before) proposals.push(...est.cuts.map(cut))
    carried.push(...proposals.map((f, i) => ({ ...f, id: `S${i + 1}` })))
  } else if (!small) history.push('Size check: skipped')
  budget()
  carried = [...carried.filter((f) => !f.id.startsWith('R')), ...priorRisks()]

  // ---- Review: round 1 the whole head, round 2 the fixes, round 3 verify only.
  phase('Review')
  reviewFrom = history.length // the deep reviewer sees review rounds only, not the size check
  const arbiter = (f, reason, phase = 'Review') => opus(`You are an independent arbiter in fresh context, read-only: you may run tests, never edit, commit or push.
Worktree ${WT} (PR ${PR}). A reviewer raised: ${JSON.stringify(f)}
The implementer rejected it: ${reason}${NOTES}
Check the code and every use the public contract allows. A single consumer cannot establish an API guarantee. Default "finding-stands"; return "rejection-valid" only if the code shows the rejection is right.`, `arbiter ${f.id}`, VERDICT, phase)

  // One fixer per batch; closure checks and arbiters judge what it did.
  async function fixer(label, intro, open, phase) {
    const fx = must(await opus(`${rules}
${intro}
${JSON.stringify(open, null, 1)}
Verify each claim against the code and every caller the public contract allows. Set correctness on every disposition, true for a behavior risk even if the reviewer missed it, false otherwise. For correctness findings, fix or revert with evidence, reject with proof, or return blocked. Never defer them.
For each id pick one action:
- fixed: real; fix it in scope with a test that fails on the old code (revert the fix, see the test fail, restore it); a "Needless complexity" fix keeps behavior, so name the existing tests that cover what it keeps instead. A P2 fix may only change, narrow or delete code.
- follow-up: a cosmetic bot nit or a real P2 whose fix would add state, a timer, a flag, a lock or a layer. Do not build it. Never for correctness or P0/P1.
- reverted: the finding is caused by one of this run's earlier fixes (${fixed.map((f) => f.id).join(', ') || 'none yet'}; a reviewer may have set causedBy). Set causedBy to that fix's id and revert it instead of patching it.
- rejected: not real; give concrete evidence.
Accepting or rejecting everything are both red flags. Return exactly one disposition per id.`, label, FIXED, phase), label)
    if (fx.outcome !== 'done') return { handBack: `${label} blocked: ${fx.reason}` }
    if (!/^[0-9a-f]{40}$/.test(fx.head)) return { handBack: `${label} returned no head SHA` }
    const known = new Set(open.map((f) => f.id)), by = new Map()
    for (const d of fx.dispositions) {
      if (!known.has(d.id)) return { handBack: `${label} returned unknown id ${d.id}` }
      if (by.has(d.id)) return { handBack: `${label} duplicated ${d.id}` }
      if (typeof d.correctness !== 'boolean') return { handBack: `${label} omitted correctness` }
      const f = open.find((x) => x.id === d.id)
      const cause = d.causedBy || f.causedBy
      if (d.action === 'reverted' && !fixed.some((x) => x.id === cause)) {
        return { handBack: `${label} reverted ${d.id} without naming a valid fix id` }
      }
      by.set(d.id, d)
    }
    const missed = open.filter((f) => !by.has(f.id))
    return missed.length ? { handBack: `${label} skipped ${missed.map((f) => f.id).join(', ')}` } : { by, head: fx.head }
  }

  // Returns the findings a disposition reopens.
  function triage(open, by) {
    const reopened = [], start = [...fixed] // several findings may name the same fix
    for (const f of open) {
      const d = by.get(f.id)
      if (d.correctness) f.correctness = true
      const cause = d.causedBy || f.causedBy
      const orig = d.action === 'reverted' && start.find((x) => x.id === cause)
      if (d.action === 'follow-up' && mandatory(f)) {
        reopened.push({ ...f, mustFix: true, scenario: `${f.scenario} [fixer said ${d.action}: ${d.reason}]` })
        by.set(f.id, { ...d, action: 'parked' })
        continue
      }
      if (d.action === 'follow-up') {
        followUps.push(`${brief(f)}: ${d.reason}`)
        decide(f, 'Follow-up', d.reason)
      }
      if (d.action === 'rejected' && !mandatory(f)) {
        rejected.push(`${brief(f)}: ${d.reason}`)
        decide(f, 'Rejected', d.reason)
      }
      if (d.action !== 'reverted') continue
      // A fix that caused a new finding is reverted; its original finding is open again.
      history.push(`${f.id} reverted ${cause}: ${d.reason}`)
      if (!fixed.includes(orig)) continue
      fixed.splice(fixed.indexOf(orig), 1)
      decide(orig, 'Open', 'The fixer reported a revert. It still needs verification.')
      if (mandatory(orig)) reopened.push({ ...orig, mustFix: true, scenario: `${orig.scenario} [fix reverted: ${d.reason}]` })
      else followUps.push(`${brief(orig)}: fix reverted, ${d.reason}`)
    }
    return reopened
  }

  // Verify fixes and reverts, and arbitrate rejected mandatory findings; the rest carries over.
  // Checks the commit the last gate passed on. stale: findings with no fix claimed that round 3 still judges, since no round follows it.
  async function verify(r, open, by, stale, phase = 'Review') {
    const claims = open.filter((f) => ['fixed', 'reverted'].includes(by.get(f.id).action))
    const disputed = open.filter((f) => by.get(f.id).action === 'rejected' && mandatory(f))
    const [checked, ...verdicts] = await parallel([
      () => claims.length || stale.length ? opus(`You check claimed fixes in fresh context, read-only in ${WT}: never edit, commit or push there.
Each claim's "before" is the commit the finding was raised on; its change is \`git diff <before>...${gatedHead}\`.
Claims: ${JSON.stringify(claims.map((f) => ({ ...f, action: by.get(f.id).action, causedBy: by.get(f.id).causedBy || f.causedBy, test: by.get(f.id).test || 'none named' })))}
For each id decide from the code at ${gatedHead} whether the finding is resolved. A "Needless complexity" finding keeps behavior: for it, "fixed" means that complexity is gone, nothing its scenario says to keep was dropped, and its named tests pass at ${gatedHead}; no old-code failure is expected. For "reverted", check the earlier fix named in causedBy is fully undone and the finding is gone. For any other "fixed", run its named test on both versions in a throwaway copy (\`git -C ${WTQ} worktree add --detach <tmp> ${gatedHead}\`; run the test; check out the non-test files from "before" and run it again; remove the copy); the old-code run must fail on an assertion about the reported behavior, not on build or setup. A P2 fix must only change, narrow or delete code: closed=false if it adds state, a timer, a flag, a lock or a layer. closed=false (with reason) also if unresolved, the test fails at ${gatedHead}, or a test was possible but none fails that way on the old code. Also read the lines each fix or revert changed: closed=false if they introduce a P0/P1 or any new correctness risk for a permitted caller, regardless of priority. Give a short public reason naming the caller and effect, without logs or private details.${stale.length ? `
No fix is claimed for these: ${JSON.stringify(stale)}
For each, closed=true only when the code it targets no longer exists at ${gatedHead} or no longer behaves as described; the reason must cite the evidence (file:line there, or the commit that removed the code). If the finding records a failed closure, the fix that failed it must also be gone. Otherwise closed=false.` : ''} One result per id.`, `closure r${r}`, CLOSURE, phase) : Promise.resolve({ results: [] }),
      ...disputed.map((f) => () => arbiter(f, by.get(f.id).reason, phase)),
    ])
    disputed.forEach((f, i) => {
      const v = must(verdicts[i], `arbiter ${f.id}`)
      if (!VERDICT.properties.verdict.enum.includes(v.verdict) || typeof v.reason !== 'string' || !v.reason.trim()) {
        throw new Error(`arbiter ${f.id} returned an invalid verdict or missing reason`)
      }
    })
    const results = new Map(must(checked, `closure r${r}`).results.map((c) => [c.id, c]))
    const left = []
    for (const f of claims) {
      const c = results.get(f.id)
      if (!c || !c.closed) left.push({ ...f, mustFix: true, title: `${f.title.replace(/ \(verification failed: .*\)$/, '')} (verification failed: ${oneLine(c?.reason || 'not checked')})` })
      else {
        decide(f, 'Fixed', c.reason)
        const d = by.get(f.id)
        if (d.action === 'fixed') fixed.push({ ...f, test: d.test || 'none' })
        else {
          const orig = reported.get(d.causedBy || f.causedBy)
          if (orig) decide(orig, 'Fix undone', c.reason)
        }
      }
    }
    for (const f of stale) {
      const c = results.get(f.id)
      if (c?.closed) {
        history.push(`${f.id} closed at HEAD: ${c.reason}`)
        decide(f, 'Fixed', c.reason)
      }
      else left.push({ ...f, scenario: `${f.scenario} [closure at HEAD: ${c ? c.reason : 'not checked'}]` })
    }
    disputed.forEach((f, i) => {
      const v = verdicts[i]
      if (v.verdict === 'finding-stands') left.push({ ...f, mustFix: true, scenario: `${f.scenario} [arbiter: ${v.reason}]` })
      else {
        rejected.push(`${brief(f)}: ${by.get(f.id).reason} (arbiter agreed: ${v.reason})`)
        decide(f, 'Rejected', v.reason)
      }
    })
    return left
  }

  for (;;) {
    const r = roundsUsed + 1, head = cx.head
    const found = [...carried.map((f) => ({ before: head, ...f })), ...reports(r)]
    // The round counts once both reviews of this head are in.
    roundsUsed = r
    reviewedHead = head
    const open = found.filter((f) => mandatory(f) || f.severity !== 'P3')
    carried = open
    remember(found)
    for (const f of found.filter((f) => !open.includes(f))) {
      followUps.push(brief(f))
      decide(f, 'Follow-up', 'Advisory finding. The workflow did not require a fix.')
    }
    history.push(`Round ${r} at ${head.slice(0, 12)}: ${cx.reviewer} ${cx.findings.length}${small ? '' : `, ${DEEP} ${dp.length}`}, ${open.length} to fix: ${found.map(brief).join('; ') || 'no findings'}`)
    log(`round ${r} on ${head}: ${open.length} to settle of ${found.length}`)
    if (!open.length) break

    const fx = await fixer(`fixer r${r}`, `Review round ${r} left these findings:`, open, 'Review')
    if (fx.handBack) return result(fx)
    const by = fx.by
    gatedHead = fx.head // a gate step, or the next round's Codex step, gates it
    const reopened = triage(open, by)
    carried = [...open, ...reopened] // what a failed check below hands back
    // A small change keeps its one round only while the fixed head still qualifies, and only when a claimed fix gives
    // the closure check a reason to read the new commit; otherwise round 2 reviews the fixes.
    let last = r === MAX_ROUNDS - 1, still = null, grew = false
    if (small && r === 1) {
      const unread = gatedHead !== head && !open.some((f) => by.get(f.id).action === 'fixed')
      if (unread) {
        if ((still = await gate('gate unclaimed fix', { count: true })).lines > SMALL_LINES) {
          small = false
          grew = true
          history.push(`No longer small after round 1 fixes: ${said(still)}, over ${SMALL_LINES}; round 2 adds the ${DEEP} review`)
        } else history.push('Round 1 fixer committed without claiming a fix; round 2 reviews that commit')
      } else if ((still = gatedHead === head ? first : await gate('gate r1', { count: true })).lines > SMALL_LINES) {
        small = false
        grew = true
        history.push(`No longer small after round 1 fixes: ${said(still)}, over ${SMALL_LINES}; round 2 adds the ${DEEP} review`)
      } else last = true
    }
    if (last) {
      if (gatedHead !== head && !still) await gate(`gate r${r}`)
      // The closure check verifies the last fixes and judges every other open finding at the gated commit; round 3, or uncounted for a small change.
      carried = await verify(r, open, by, reopened)
      const counted3 = r === MAX_ROUNDS - 1
      if (counted3) roundsUsed = MAX_ROUNDS
      reviewedHead = gatedHead
      history.push(`Round ${r} settled: carried ${carried.map((f) => f.id).join(', ') || 'none'}`)
      history.push(`${counted3 ? 'Round 3 (verify only)' : 'Verify (not counted)'} at ${reviewedHead.slice(0, 12)}: ${carried.map(brief).join('; ') || 'nothing open'}`)
      break
    }
    if (gatedHead === head) {
      // The fixer changed nothing, so there is nothing new to review: settle its rejections and carry what stands.
      carried = [...(await verify(r, open, by, [])), ...reopened]
      history.push(`Round ${r} settled: carried ${carried.map((f) => f.id).join(', ') || 'none'}`)
      if (!carried.length) break
      cx = { ...cx, findings: [] }
      dp = []
      continue
    }
    // The closure check of these fixes needs nothing from the next round's reviews, so all three run together.
    const fixIds = [...fixed.map((f) => f.id), ...open.filter((f) => by.get(f.id).action === 'fixed').map((f) => f.id)]
    let left
    ;[left, cx, dp] = await all(() => verify(r, open, by, []), () => codex(`codex r${r + 1}`, { since: head }), async () => small ? [] : deepReview(r + 1, grew ? BASE : head, fixIds))
    if (cx.head !== gatedHead) throw new Error(`codex r${r + 1} reviewed ${cx.head}, not the fixer's head ${gatedHead}`)
    carried = [...left, ...reopened]
    history.push(`Round ${r} settled: carried ${carried.map((f) => f.id).join(', ') || 'none'}`)
  }
  if (carried.length) return result({ handBack: 'findings still open after the last round' })

  // ---- Bots: advisory threads on the final head, read once with no wait. They start no round, and a bot with no
  // result on the head is listed, never waited for.
  phase('Bots')
  // Review-bot logins (check-run app slugs); only threads these accounts open, as GitHub Apps, reach the fixer.
  const BOTS = ['coderabbitai', 'cursor'].map((b) => JSON.stringify(b)).join(', ')
  const BOT_Q = 'query($id:ID!,$endCursor:String){node(id:$id){... on PullRequest{headRefOid commits(last:20){nodes{commit{oid statusCheckRollup{contexts(first:100){nodes{__typename ... on CheckRun{name status conclusion title checkSuite{app{slug}}} ... on StatusContext{context state description creator{login}}}}}}}} reviewThreads(first:100,after:$endCursor){pageInfo{hasNextPage endCursor} nodes{id isResolved path line comments(first:1){nodes{author{__typename login} body}}}}}}}'
  // One entry per bot check seen on any PR commit; note says why it gave no review on the head.
  const BOT_STATE = `.data.node as $n | [$n.commits.nodes[].commit | .oid as $o | .statusCheckRollup.contexts.nodes[]? | select((.creator.login // .checkSuite.app.slug // "") | IN(${BOTS}))
| {oid: $o, name: (.context // .name), note: (.description // .title // ""), pending: (.state == "PENDING" or .state == "EXPECTED" or (.status // "COMPLETED") != "COMPLETED"), skipped: (.conclusion == "SKIPPED")}]
| group_by(.name) | map(([.[] | select(.oid == $n.headRefOid)] | last) as $h | {name: .[0].name,
note: (if $h == null then "no result on the head yet" elif $h.pending then "still pending" elif $h.skipped then "skipped" elif ($h.note | test("rate.?limit|skipped"; "i")) then $h.note else null end)})`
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
  // One snapshot of the PR, retried at once on a failed query or pages from different heads. Prints the PR head, the bots
  // with no review on it and why, the file of open bot threads, their count and the first PAGE.
  const botRead = `cd ${WTQ} && g="$(git rev-parse --absolute-git-dir)" && f="$g/converge-bots.json" && t="$g/converge-bot-threads.json" && id="$(gh pr view ${q(PR)} --json id -q .id)" && s='' && for i in 1 2 3; do
{ gh api graphql --paginate -f query=${q(BOT_Q)} -f id="$id" > "$f.pages" && jq -s '. as $p | if ([.[].data.node.headRefOid] | unique | length) != 1 then error("the head moved between pages") else . end | .[0] | .data.node.reviewThreads.nodes = [$p[].data.node.reviewThreads.nodes[]]' "$f.pages" > "$f" && s="$(jq -c ${q(BOT_STATE)} "$f")"; } 2> "$f.err" && break; s=''
done; [ -n "$s" ] || { tail -c 500 "$f.err"; exit 1; }; jq -c --arg f "$f" ${q(BOT_JQ)} "$f" > "$t" && echo "REMOTE=$(jq -r .data.node.headRefOid "$f")" && echo "SILENT=$(jq -c '[.[] | select(.note) | "\\(.name): \\(.note)"]' <<<"$s")" && echo "THREADS=$t" && echo "COUNT=$(jq length "$t")" && jq -c '.[:${PAGE}][] | {id, thread, severity, file, line, title: .title[:80]}' "$t"`
  const say = (d, sha) => `${{ fixed: `Fixed in ${sha}`, reverted: `Reverted in ${sha}`, 'follow-up': 'Follow-up, not in this PR' }[d.action] || 'Not changed'}: ${d.reason}`.replace(/\s+/g, ' ')
  const w = await sh('read bots', botRead, 'Bots')
  const m = w.output.match(/REMOTE=(\w+)\s+SILENT=(.*)\s+THREADS=(.+?)\s+COUNT=(\d+)(?:\s|$)/)
  if (w.exitCode !== 0 || !m) throw new Error(`bot read failed\n${w.output.slice(-800)}`)
  if (m[1] !== gatedHead) return result({ handBack: `the PR head is ${m[1]}, not the reviewed ${gatedHead}` })
  const silent = JSON.parse(m[2])
  const file = m[3].trim(), threads = await readAll('read bot threads', file, '.', w.output.split('\n').filter((l) => l.startsWith('{"id"')), Number(m[4]), '{id, thread, severity, file, line, title: .title[:80]}', 'Bots')
  if (threads.some((t, i) => t.id !== `B${i + 1}`)) throw new Error(`bot threads: read ${threads.map((t) => t.id).join(' ')} of ${m[4]}`)
  const botHead = gatedHead, open = threads.map((f) => ({ ...f, before: botHead, scenario: `the bot's comment is entry ${f.id} in ${file}` }))
  carried = open
  remember(open)
  // Bot labels alone cannot rule out a correctness problem.
  const serious = open.filter(mandatory)
  if (serious.length) return result({ handBack: `unresolved P0/P1 bot thread(s), which may predate the last fixes: ${serious.map((f) => f.id).join(', ')}` })
  let by = new Map(), left = [], sha = botHead
  if (open.length) {
    const fx = await fixer('bot fixer', 'Read every bot thread, including nits. Classify rejected claims too. Never edit code for cosmetic nits—mark cosmetic nits follow-up with correctness false. Hand back real P0/P1 bugs.', open, 'Bots')
    if (fx.handBack) return result(fx)
    by = fx.by
    sha = gatedHead = fx.head
    const reopened = triage(open, by)
    carried = [...open, ...reopened]
    if (sha !== botHead) await gate('gate bots', { phase: 'Bots' })
    left = [...(await verify('bots', open, by, [], 'Bots')), ...reopened]
  }
  // Only claimed fixes are closure-checked, so a commit with none was never reviewed; hand back before settling any thread on it.
  if (sha !== botHead && !open.some((f) => ['fixed', 'reverted'].includes(by.get(f.id).action))) return result({ handBack: `the bot fixer moved HEAD to ${sha} without a fix to check` })
  const settled = open.filter((f) => !left.some((l) => l.id === f.id))
  bots.push(...settled.map((f) => `${brief(f)}: ${say(by.get(f.id), sha)}${A.replyBots === true ? '' : ' (reply not posted: replyBots is off)'}`))
  const rp = A.replyBots === true && settled.length && await sh('reply to bot threads', `cd ${WTQ} && ${settled.map((f) => `t="$(jq -er --arg i ${f.id} '.[] | select(.id == $i) | .thread' ${q(file)})" && gh api graphql -f query=${q(BOT_M)} -f t="$t" -f b=${q(say(by.get(f.id), sha))} > /dev/null`).join(' && ')}`, 'Bots')
  if (rp && rp.exitCode !== 0) throw new Error(`bot thread replies failed\n${rp.output.slice(-800)}`)
  carried = left
  if (left.length) return result({ handBack: 'findings still open after the bot fixes' })
  reviewedHead = sha // bot fixes are closure-checked like round 3; the record names the head that is ready
  // The bot read came before the bot fix, so it says nothing about the fixed head.
  bots.push(...(sha === botHead ? silent : [`Not read on ${sha}: the bot fix came after the bot read`]))
  return result({ ready: true })
} catch (e) {
  // A failure still reports the rounds it used, so the next run cannot reset the cap.
  return result({ handBack: `failed: ${e.message || e}` })
}
