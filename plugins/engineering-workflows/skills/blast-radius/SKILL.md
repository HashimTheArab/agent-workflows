---
name: blast-radius
description: Use for risky diffs (concurrency, persistence, protocol, auth, public API) or adversarial review ("interrogate", "blast radius", "what could this break") where claims must be proven against real code rather than argued in prose.
---

# Blast Radius & Proof-First Interrogation

Find what a change breaks beyond the diff, and prove both safety claims and findings against real code. A convincing writeup without a run or traced execution proves nothing.

## Proof Ladder

Climb as far down this ladder as is cheap, and state where each claim stopped:
1. **Asserted** — worthless on its own; never blocks a PR.
2. **Cited** — real `file:line` or dependency source.
3. **Traced** — step-by-step execution from an existing caller or boundary showing the exact failure or impossibility.
4. **Ran** — failing test, repro script, or command output against real code.
5. **Live repro** — reproduced in the running app or target environment.

## Part 1: The One Safety Fact (For Risky Diffs)

Before listing hypotheticals, identify **the one load-bearing fact the change is safe because of** (e.g. "writes only run under `s.mu` after destination validation"). Prove that fact at rung 3–5. If it fails, stop — you found the real bug.

Look where grep stops: wire/disk formats, cross-language or older-client readers, lock order, teardown/relog paths, and dependency source code.

## Part 2: Adversarial Interrogation (Blocking Bar)

When challenging a diff or design:
- **A blocking finding survives only if:**
  1. `severity` is `P0` (crash, data loss, security/privacy breach, anticheat/protocol violation) or `P1` (wrong behavior normal users/callers hit).
  2. `origin` is `introduced`, `newly-reached`, or `breaks-outcome` (unrelated pre-existing base issues go to follow-ups).
  3. `faults <= 1` (triggered in normal operation or a single realistic failure, never a multi-fault chain like "SIGKILL mid-rename + corrupt journal + manual file edit").
  4. `evidence_rung >= 3` (concrete real caller trace or failing command/test output).
  5. It does not contradict the PR's frozen `nonGoals`.
- Leave out style, naming, speculative future-change risks, and unverified prose concerns. **No findings is a valid result.**

## Output

- **The one safety fact**: statement, proof rung reached, and evidence (or `unproven`).
- **Verified blocking findings**: structured `{severity, file, line, title, who, trigger, effect, evidence, evidence_rung, origin, faults, contradicts_non_goal, adds}`.
- **Cleared / Follow-ups**: checked-and-safe items and out-of-scope or multi-fault notes in one line each.
