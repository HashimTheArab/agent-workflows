---
name: delivery-loop
description: Use when diagnosing a bug, implementing a fix or feature, or changing executable behavior, through to a reviewed, ready pull request.
---

# Delivery Loop

Build the smallest change that meets the frozen problem contract. Subtract dead weight before adding code. Follow stricter repository and owner rules for gates, device checks, rollout, and merge rights.

## Rules

These lines are synced into repo `AGENTS.md` files by `scripts/agents_block.py`. Edit them only here.

<!-- agents-block:start -->
- Investigate solo and read-only. Before coding, freeze a **Problem Contract** (at most 5 observable outcomes, explicit `nonGoals`, and owned files) without prescribing implementation or using universal quantifiers (`never`, `any`, `all`) unless marked `grave`. Only the owner changes the contract after Commit 1.
- Subtract before adding. Make the smallest change at the owning layer and delete what it replaces in the same PR. Open the draft PR at Commit 1 so every round is tracked.
- Route deterministically: `<=150` non-test lines on non-risky paths use `codex-review --pr` (one review + one `--since` delta check); larger or risky changes use `converge-pr` (one full discovery review, one neutral pre-fix judge, one verified fix batch, one `--since` delta verify). Never run multi-round unanimous code panels.
- Hard mechanical stops (pause and hand back to the owner; never auto-rewrite): gross non-test additions grow `>+200` after draft (with net `>250`), total gross non-test additions exceed `800` (with net `>300`) without `owner-accepted`, or a judge flags `redesign`.
- Findings use the fact-grounded schema (`origin`, `faults`, `evidence_rung`, `contradicts_non_goal`, `adds`). Code blocks only `P0/P1` findings that are `introduced`, `newly-reached`, or `breaks-outcome`, need `<=1` fault, reach rung `>=3` (real trace or run), and do not contradict `nonGoals`. Pre-existing unrelated, multi-fault, or speculative risks go to follow-ups.
- Attack the premise: at most 2 review rounds per PR. If a fix causes a new P0/P1, revert the fix instead of stacking patches, and escalate for redesign. Never weaken tests or undo frozen outcomes to satisfy review.
- One role map on every host: fixer family must differ from reviewer family. Second-family review runs only on risky paths or explicit `deep: true`, never blindly from a profile. Never swap reviewer family mid-PR on quota; stop and report.
- Only review tooling writes `Clean head`; only the owner writes `owner-accepted` or authorizes merges, force-pushes, deploys, and spending. Read advisory bots once on the final head without auto-editing code.
- Before handoff, report **Independent reviewer status** (reviewer, SHA, blocking/dropped counts, judge decisions, CI, and Review record) and end the PR body with `Built by`.
<!-- agents-block:end -->

## 1. Cut (Before Code)

- Ask first what the cheapest change is that removes the harm. If a 20–100 line surgical fix meets the contract, take it.
- Write the **Problem Contract** before editing:
  - **Outcomes** (<=5 observable behaviors; no types, locks, files, or line caps).
  - **Non-goals** (explicit threat-model boundaries: what this PR does *not* solve, e.g. crash mid-microsecond rename, legacy format migration).
  - **Owned files** (explicit edit boundary).
- Risky changes (concurrency, persistence, protocol, auth, security, migrations, exported APIs, shared state) get a short **Design note** before code: state owner, lifetime, failure mode, rollout, and **the one safety fact** the change relies on (see `blast-radius`). If the shape is genuinely contested, run `advisory-panel` **once before code**, never after.

## 2. Build

- For a bug, reproduce it on the real surface first and verify a test that fails on base and passes on the fix.
- No speculative guards, parallel state owners, compatibility layers, or swallowed errors. If two attempts sharing one premise fail the same check, stop and **attack the premise**.
- Open the PR at Commit 1 with a briefing under 40 lines: `## Why`, `## What changed`, `## Problem contract` (Outcomes + Non-goals), `## Blast radius` (risky PRs only), `## Verification`.

## 3. Review & Judge (Single Discovery + Delta Verify)

Use the installed commands or `node <marketplace>/scripts/<command>.js` (`~/.codex/.tmp/marketplaces/hashim-workflows` in Codex, `~/.claude/plugins/marketplaces/hashim-workflows` in Claude Code). Its `models.json` alone sets every model, effort, and role.

- **Fast path (`<=150` non-test lines, non-risky):** run `codex-review <base> --pr <n> --done "<outcomes>" --non-goals "<nonGoals>"`. If clean, done. If blocking findings exist, fix once and verify with `--since <reviewed-sha>`.
- **Full path (`>150` lines or risky):** run `converge-pr` (unified Node engine across all hosts).
  1. **Discovery:** Independent blind reviewer(s) inspect the diff against the frozen contract (2nd family only when `deep: true` or risky).
  2. **Deterministic filter (`scripts/policy.js`):** Drop/demote findings with `unrelated-pre-existing`, `faults >= 2`, `evidence_rung < 3`, or `contradicts_non_goal: true`.
  3. **Neutral pre-fix judge (1 cross-family call):** Rules on all remaining blocking findings at once with no default bias: `fix`, `descope`, `not-real`, or `redesign`. Any `redesign` verdict stops the run cleanly for the owner.
  4. **Repair:** Fixer addresses only `fix` verdicts and verifies each locally. If gross growth `>+200` (with net `>250`) or total gross `>800` (with net `>300`), stop and hand back without pushing.
  5. **Delta verify:** After a `Clean head`, small fixes (`<=200` cumulative non-test lines) verify with `codex-review <base> --since <clean head> --pr <n>`.
- **No silent contract drift:** Changing `outcomes` mid-PR requires recorded owner steering.

## 4. Handoff

- Report **Independent reviewer status** concisely (drop empty tables when there are 0 findings): reviewer(s), head SHA, blocking vs demoted/dropped counts, judge verdicts, CI status, and Review record.
- Hand back immediately when a mechanical stop trips, a judge calls `redesign`, a product trade-off surfaces, or quota/access blocks a step.
