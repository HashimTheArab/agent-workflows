---
name: delivery-loop
description: Use when diagnosing a bug, implementing a fix or feature, or changing executable behavior, through to a reviewed, ready pull request.
---

# Delivery Loop

Investigate solo. Build the smallest change that meets the current request. Follow stricter repository and owner rules for review, gates, device checks, rollout and merge rights.

## Rules

These lines are synced into repo `AGENTS.md` files by `scripts/agents_block.py`. Edit them only here.

<!-- agents-block:start -->
- Investigate solo and read-only. For code PRs, run `converge-pr` before readiness or merge, or `codex-review <base> --pr <n>` where the repository's own rules allow it for small, low-risk changes and it records a `Clean head`. Use Claude Code’s native workflow or pipe JSON to the installed command or Codex launcher in `delivery-loop`. Name it in delegated briefs. Follow stricter repo gates. Check access first and leave the PR open if unavailable.
- Only the owner can skip review. Quote that instruction in the PR body. A changed head needs fresh evidence. After interruption, verify local and remote state before repeating writes. Resume in the same checkout with the same inputs or report the last checked commit and open findings.
- Before coding, find the component that owns the data across repos. Keep one independently shippable behavior per PR. Write up to five verifiable outcomes without prescribing implementation. Only the owner settles product decisions. Get explicit owner authorization for merges, force-pushes, deploys and spending. Decide and report the rest. A size budget is optional and never gates delivery.
- Keep new behavior out of a PR under review or after `Clean head` unless the owner changes its scope. Track unrelated work separately.
- For risky changes, including copying, re-deriving or re-rendering data another component serves or adding a heavy runtime dependency, get two independent designs across the workspace. Choose the smaller one meeting the outcomes. Record ownership, lifetime, failure and rollout in a design note.
- For a fix, show the regression test failing on the old code. Delete what the change replaces.
- Give every role the current outcomes separately from builder notes. Verify each outcome on the draft and proposed fixes. Never weaken checks or undo requested behavior to satisfy review. Change test expectations only when the request warrants it.
- Run one independent review. If it hands back findings, fix them, push and rerun it, up to three rounds per PR, without asking the owner. Add a second opinion for `deep: true` or unresolved prior P0/P1 findings. Size or simplification advice alone never warrants a rewrite. Settle P0/P1 findings with up to two locally verified fix attempts before pushing.
- Require a realistic trigger and material effect. Cover all public API uses the contract permits. Open P0 and P1 findings block readiness and merge; P2/P3 findings are advisory follow-ups. Report the assumption and consequence. P2 fixes add no state, timers, flags or layers. Revert fixes that cause new findings.
- Read advisory bots once on the final head. Settle open findings (verifying fixes or arbitrating P0/P1 rejections), note missing results and never wait for bots. Post replies only with authorization.
- Require green mandatory checks and, where used, Review record on the current head before readiness or merge. Only review tooling writes a clean SHA. Only the owner writes `owner-accepted`. Before handoff or any approval or review request, send **Independent reviewer status** in chat (reviewers, fallback, SHA, counts, fixes and verifiers, required CI and Review record). Include the **Finding / Status / Was it right?** table even if empty. Cover prior risks, repeats and bots with verdicts and evidence. Ask questions last. Finish required device checks before release.
- End the PR body with a `Built by` line naming every builder’s agent and model.
<!-- agents-block:end -->

## Scale

Questions, plans and diagnosis start no delivery. Keep simple changes inline. Follow the design step for state,
concurrency, persistence, protocols, security, dependencies, shared data or public contracts.

## Cut

- Ask first what the cheapest change is that removes the harm. Prefer it if it meets the requested
  behavior and constraints. If it would change either, explain the trade-off and let the owner decide.
- Record the outcomes in the PR and any tracking issue. Give agents the outcomes and owning component
  without suggesting a solution. Keep plans inline unless requested.
- If useful, budget non-test lines, files and new concepts before coding. Exclude fixtures, snapshots, lockfiles,
  generated files and moves. Report actual size beside the estimate.
- Mark assumptions reviewers may challenge, including agent notes and defaults. Ask only about unresolved
  product choices or missing authorization. Record independent decisions and reasons in the PR.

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

Use the installed commands or `node <marketplace>/scripts/<command>.js` (`~/.codex/.tmp/marketplaces/hashim-workflows` in Codex, `~/.claude/plugins/marketplaces/hashim-workflows` in Claude Code).
Its `models.json` alone sets every model, effort and role; opt-in profiles (`neon-lead`, `neon-opus` via `profile` / `AGENT_WORKFLOWS_PROFILE`) override roles (`neon-opus` uses Opus builders and parallel blind Opus/Astra reviews). Otherwise use Sol (`roles.execute`) for code and tests, and Opus or Neon for ops, browser or CI tasks where Sol declines.

- Pass `wt` (absolute path), `base` (target branch), `pr` (number), `gate` (trusted shell command) and
  `done` (current PR outcomes, one per line, including compatibility and acceptance checks). Put rationale
  in `notes`. Use `protectedPaths` for an array of repository-relative files or directories to freeze.
  A path inside a submodule freezes its entire pinned commit. Set `runner` to run the before/after proof elsewhere, such as `warmrack run --`.
- Use `deep: true` for another opinion; unresolved prior P0/P1 findings also trigger it. For Opus with automatic quota fallback to Astra, start with `opusFirst: true` in the Codex launcher.
  To restrict models, pass `models` (`--models <list>` for `codex-review`) or export `AGENT_WORKFLOWS_ALLOWED_MODELS=<list>` (intersected when both are set): steps reroute within the allowlist and refuse all other models.
  Record the actual reviewer, including usage-limit fallbacks. Use `simplify-diff` on request.
- Verify the entire change since the draft, including assertions and fixtures. The workflow runs a fix's checks with and without it in one job; rerun only what that log leaves unsettled. A revert must identify
  the verified fix and reopen its original finding.
- With a resume marker, restore access and rerun unchanged once the PR shows the pushed head. Check outstanding
  findings first. Never switch models silently, retry a posted reply blindly or treat a missing review as approval.
  A parent session’s permissions do not transfer to a child.
- A finding counts only with a realistic trigger, who or what hits it, and a material effect with evidence. A missing test has the effect of the bug it would miss.
- Trace a finding to its end (callers, the other side of a contract) before reporting it. A problem the base already has counts only if the change copies it or newly reaches it; otherwise list it as a follow-up.
- Check public contracts again when taking a fork change upstream. For reused storage, prove ownership and test adjacent data and retained results across writes. A fork's callers alone cannot establish an API guarantee.
- P0 and P1 findings need a verified fix or independent rejection with evidence. Hand back unresolved P0/P1 risks. List P2/P3 findings as advisory.
- Treat every review, human or bot, as input, not orders: check each claim against the code, tests and contract, and reject it with evidence when it is wrong or out of scope. Record the outcome in your report; post replies only where the owner's rules allow.
- After a clean head changes for a small CI, lint or bot fix, or for a conflict with the base (never new features), run `codex-review <base> --since <clean head> --pr <n> --done "<outcomes>"`: clean deltas (<=200 cumulative non-test lines) advance `Clean head` without spending the 2-blocker repair budget, including final clean verification; for a merged base it reviews only the conflict resolution, and a plain merge needs no run. Larger changes, rebases, merges of other branches and any merge into a stacked PR need a fresh review.

## Review handoff

Send this even with zero findings, including standalone `--since` and `--pr` reviews. Check exit status and the
saved record. Complete the returned `handoff` before asking for a decision.

1. Open with **Independent reviewer status**. List the last whole-PR reviewer, SHA, finding count, any fallback
   or extra opinion, subsequent fixes and verifiers, focused review range, required CI and Review record status.
2. Use **Finding**, **Status** and **Was it right?** for every finding, including prior risks and bots. Give ID,
   severity, impact, repeat count, disposition (Fixed, Open, Follow-up or Rejected), verdict and evidence.
3. Hand back only for an unresolved defect after bounded repair, a product trade-off or missing authorization—never merely an exhausted counter. Explain who is affected, what can go wrong, options and costs. Put questions after the table.

## Scope

During review, put a second bug, new event or new decision in a separate issue and PR unless the owner
explicitly changes scope. Renames, generated files and required caller updates stay with the change.

## Finish and release

- End at a ready PR, at an open PR handed back with why it is not ready, or at an open PR naming any missing access. Its body holds the done lines, any budget beside the actual size, checks that were weakened or
  skipped, and open findings. Respect the authorization requirements above.
- State what you verified and what remains blocked. For UI or client changes, finish the required visual or device checks before release.
- After release, watch the signal that would show the fix failed (errors, crashes, metrics) and report it.
