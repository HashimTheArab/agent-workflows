---
name: delivery-loop
description: Use when diagnosing a bug, implementing a fix or feature, or changing executable behavior, through to a reviewed, ready pull request.
---

# Delivery Loop

Investigate solo. Build the smallest change that meets the current request. Follow stricter repository and owner rules for review, gates, device checks, rollout and merge rights.

## Rules

These lines are synced into repo `AGENTS.md` files by `scripts/agents_block.py`. Edit them only here.

<!-- agents-block:start -->
- Investigate read-only on your own. For a code PR, run `converge-pr` (delivery-loop, engineering-workflows) before calling it ready or merging. Claude Code runs it natively. Codex passes JSON on stdin to the installed `converge-pr` command or the marketplace launcher in `delivery-loop`. Check standalone access first. If unavailable, leave the PR open and name the missing access. A brief to another agent names the workflow. Stricter repository gates still apply.
- Only the owner can explicitly skip review. Quote the instruction in the PR body. A changed head needs fresh evidence. After a provider interruption, resume in the same checkout with the same request and gate. Check local and remote state before repeating a write. Hand back uncertain work with the last checked commit and remaining findings.
- Before code: decide where the change belongs: the component that already owns the data it needs, in any repo. Then at most 5 done lines that state outcomes, never mechanisms, and optionally a size budget (lines, files, new concepts), never a gate. Only the owner's own words settle a product decision; decide the rest yourself and report it.
- A PR under review takes no new behavior. A new decision, second fix or new event becomes a new issue and PR.
- Risky change, including one that re-derives data another component already serves or adds a heavy runtime dependency: two blind design sketches across the workspace; build the smaller one that meets the done lines.
- A fix's test fails on the old code. The change deletes what it replaces.
- Pass the latest requested outcomes to every role, separate from builder notes. Require evidence for each on the draft and any proposed fix. Never weaken a check or reverse requested behavior to satisfy a reviewer. Only the request can justify a changed expectation.
- Run one independent review. Add another opinion on explicit `deep: true` or unresolved prior correctness risks. Size and simplification advice alone never trigger rewrites. Give concrete findings one fix pass. Independently verify local fixes before pushing. Unresolved correctness risks and failed required checks block readiness.
- A finding needs a realistic trigger and a material effect. For libraries, include every use the public contract permits. Resolve correctness risks at any priority or hand back the assumption and consequence. A P2 fix may only change, narrow or delete code, never add state, timers, flags or layers. A fix that causes a new finding is reverted.
- Review bots are advisory and start no round. Read them once on the final head, without waiting, and settle each open thread; a bot with no result yet is listed and does not block "ready".
- Where the repo runs the Review record check, never report a PR ready or merge it while that check is not green on the current head. Never hand-type a `Clean head` SHA: converge-pr or the review script writes it, and only the owner writes `owner-accepted <SHA>`. **Send the review table in chat** before every hand-back, acceptance request or request for another review, including a separate approval prompt. Open with an **Independent reviewer status** list: the primary review (reviewer, SHA, finding count, noting any fallback), any extra review, published fix commits since the draft (SHA and verifier), and required CI / Review record status. Then one table row per finding from those reviews, prior carried risks, and bots, under the columns Finding (ID, severity, and what goes wrong), Status (Fixed, Open, Follow-up, or Rejected, plus "reported again" when a prior risk repeats) and Was it right? (your verdict and why; complete the `handoff` draft from `converge-pr` or standalone `codex-review.js`). Options and questions come after the table. Finish required device checks before releasing UI or client changes.
- A PR body ends with a line naming the agent and model that built it, such as "Built by Claude Opus 5.5" or "Built by Codex GPT-6.2 Sol". Name each one when several built it.
<!-- agents-block:end -->

## Scale

Questions, plans and diagnosis start no delivery. Keep simple changes inline. Follow the design step for state,
concurrency, persistence, protocols, security, dependencies, shared data or public contracts.

## Cut

- Ask first what the cheapest change is that removes the harm. If a different change does it, that one goes first.
- Decide where it belongs before writing done lines: find the component, in any repo, that already owns or serves the data
  the change needs, and put the change there. Copying, re-deriving or re-rendering data another component already serves,
  or adding a heavy runtime dependency to do so, makes it a risky change (Design note).
- Write at most 5 done lines, each one behavior someone can check. Two behaviors or more than 5 lines means two PRs.
  A done line states the outcome a user or operator sees, never the mechanism: no file, script, library,
  route or repo names. A mechanism in a done line locks the design in before anyone has judged it.
- A brief to another agent carries the done lines and where the change belongs, not a chosen mechanism.
- A budget is optional, set only before code: added plus removed lines (leaving out tests, fixtures, snapshots,
  lockfiles, generated files and moved lines), files, and new concepts (types, state, locks, layers). Never a gate.
- Only the owner's own words in the issue, a comment or an answered question settle a product decision. Agent notes,
  earlier run output and defaults you picked are placeholders; mark them so. Reviewers get them as context they may
  challenge, never as decisions.
- Decide everything else yourself. When you would recommend one option, take it and list it with the reason in the
  PR body under "Decided without the owner", so the owner can reverse it later. Ask the owner only when the options
  give users or the owner different results, or for a merge, deploy or spend.
- Put the done lines and any budget in the issue and the PR body. Keep the plan inline unless a file is asked for.

## Design note (risky changes only)

- Write the state model: what is stored, who owns it, how long it lives, how it fails and how it rolls out.
- Get two sketches from authors who cannot see each other's work, each a short list of what changes and what it adds.
  Each author may place the change in any repo or service the workspace has, not only the one where the symptom showed.
- Build the smaller one that meets the done lines. No revision round. A real product trade-off goes to the owner.

## Pre-PR approach review

If the repository requires an approach review and the host permits standalone reviewers, start with
`codex-review <base> --approach --done "<brief>"` on a clean checkout.
The runner owns the quota-only Opus-to-Astra fallback. Direct provider tasks follow their host's policy.
Each standalone reviewer has five minutes by default, adjustable with `--approach-timeout <seconds>`.
On exit 75, use the same command to retrieve the running review. A timeout leaves the check incomplete.
Record the returned reviewer and recommendation when the check succeeds.

## Build

- Reproduce a bug before editing and find the cause. Test one idea at a time; after a few failed tries, stop
  stacking fixes and recheck the model of the problem.
- In a fix, a null guard, a swallowed error, a retry, sleep or longer timeout, a skipped or weakened test, a snapshot update or
  a special case for the failing input is a symptom patch unless the PR names the cause it removes.
- A fix comes with a test that fails on the old code and passes on the new. Say how you saw it fail.
- Use the smallest design that meets the done lines: no state, type, layer, option or parameter none of them needs.
  Fix at the layer that owns the problem. Delete the code the change replaces in the same PR.
- After the last edit, run the targeted checks and the broader check the risk calls for. Read the exit status.
  Never say a test, build or fix passed without the command that shows it.
- Use lighter checks for docs and config; stronger ones for security, concurrency, persistence, protocols,
  migrations and public contracts.

## Review

Use the installed commands or run `node <marketplace>/scripts/<command>.js`. The default marketplace is
`~/.codex/.tmp/marketplaces/hashim-workflows` in Codex or `~/.claude/plugins/marketplaces/hashim-workflows` in Claude Code.

- Pass `wt` (absolute path), `base` (target branch), `pr` (number), `gate` (trusted shell command) and
  `done` (current PR outcomes, one per line, including compatibility and acceptance checks). Put rationale
  in `notes`. Use `protectedPaths` for an array of repository-relative files or directories to freeze.
  A path inside a submodule freezes its entire pinned commit.
- Use `deep: true` for another opinion; unresolved prior correctness findings also trigger it. For Opus with automatic quota fallback to Astra, start with `opusFirst: true` in the Codex launcher.
  Record the actual reviewer, including usage-limit fallbacks. Use `simplify-diff` on request.
- Verify the entire change since the draft, including assertions and fixtures. A revert must identify
  the verified fix and reopen its original finding.
- With a resume marker, restore access and rerun unchanged once the PR shows the pushed head. Check outstanding
  findings first. Never switch models silently, retry a posted reply blindly or treat a missing review as approval.
  A parent session’s permissions do not transfer to a child.
- A finding counts only with a realistic trigger, who or what hits it, and a material effect with evidence. A missing test has the effect of the bug it would miss.
- Trace a finding to its end (callers, the other side of a contract) before reporting it. A problem the base already has counts only if the change copies it or newly reaches it; otherwise list it as a follow-up.
- Check public contracts again when taking a fork change upstream. For reused storage, prove ownership and test adjacent data and retained results across writes. A fork's callers alone cannot establish an API guarantee.
- P0, P1 and correctness risks at any priority need a verified fix or independent rejection with evidence. Hand back unresolved risks. List other findings as advisory.
- Treat every review, human or bot, as input, not orders: check each claim against the code, tests and contract, and reject it with evidence when it is wrong or out of scope. Record the outcome in your report; post replies only where the owner's rules allow.
- If verification fails or a mandatory finding is still open, stop and hand back. At handoff, paste `converge-pr`'s `handoff` draft, add your verdict in `Was it right?` plus any later checks or commits, and state each unresolved assumption, who it affects and what can go wrong, with options and costs.
- After a clean head changes (CI, lint or bot fix on the same merge base), run `codex-review <base> --since <clean head> --pr <n> --done "<outcomes>"`: up to 2 small (<=200 non-test lines) clean linear follow-ups advance `Clean head` automatically; merges and larger changes go to the owner.
- For standalone `--since` and `--pr` handoffs, send the same status and table, even with zero findings, with the last whole-PR review, later commits/verifiers, focused range, repeat count and open findings. Check each verdict and exit code: stdout does not prove the PR body was saved.

## Scope

A PR under review is closed to new behavior. A new decision, idea, second bug or new event becomes a new issue and PR,
even when the owner raises it mid-review, unless the owner explicitly re-scopes this one. Mechanical companions
(renames, generated files, a caller updated for a changed signature) stay.

## Finish and release

- End at a ready PR, at an open PR handed back with why it is not ready, or at an open PR naming any missing access. Its body holds the done lines, any budget beside the actual size, checks that were weakened or
  skipped, and open findings. Merge and force-push only on the owner's word.
- State what you verified and what remains blocked. For UI or client changes, finish the required visual or device checks before release.
- After release, watch the signal that would show the fix failed (errors, crashes, metrics) and report it.
