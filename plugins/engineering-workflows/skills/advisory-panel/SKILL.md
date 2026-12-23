---
name: advisory-panel
description: Use when a lead coordinator needs fast, read-only cross-family input from a multi-model advisory panel before making an architecture, design, sequencing, or non-obvious coding decision.
---

# Advisory Panel

Run a lightweight, read-only cross-family advisory panel so a lead coordinator (such as Gemini Neon under `models.json`
`profiles["neon-opus"]`) can stress-test architecture, design, sequencing, and non-obvious coding decisions before
delegating implementation.

- External industry practice or live version facts belong to `best-practice-research`.
- Blind judging of finished artifacts against a frozen bar belongs to `review-against-standards`.
- Code implementation, review, and PR verification belong to `delivery-loop`.

## Decision authority

- The lead coordinator (`coordinator` in the active profile) owns every architectural, design, coding, sequencing, and
  merge decision, subject to owner authorization for product choices, merges, force-pushes, deploys, and spending.
- Panelists are **purely advisory**: no voting, no committee consensus, and no panelist edits or delegations.

## When to convene vs. skip

- **Convene** for architecture boundaries, data ownership, state/concurrency/protocol design, migration or PR
  sequencing, and non-obvious implementation trade-offs where a wrong call is costly to unwind.
- **Skip** for mechanical edits, trivial fixes, settled repo rules, or questions answered by reading one file or
  running one check.

## 1. Frame a neutral brief

Write one short brief that every panelist receives unchanged:

- **Decision & constraints**: the concrete question, owner constraints, invariants, and what must stay unchanged.
- **Code pointers**: exact files, symbols, diffs, or logs to inspect.
- **Neutral framing**: omit the coordinator's leaning, preferred option, or leading hints. An agent handed a hypothesis
  tends to confirm it.
- **Bounded output**: recommended option, concrete risks or failure modes, codebase invariants others might miss, and
  rejected alternatives in one line each, citing file and line for every codebase claim.
- **Read-only**: no edits, commits, pushes, messages, or child delegations.

## 2. Run the panel in parallel

- Read `roles.panel` from `models.json` (three distinct model families: `opus`, `astra`, `neon`), respecting any active
  `AGENT_WORKFLOWS_ALLOWED_MODELS` allowlist.
- Launch all panelists in parallel in fresh read-only contexts via the host's delegation tool. None sees another
  panelist's answer. If fewer families are available, state plainly which ran; never substitute silently.

## 3. Synthesize on evidence, not vote

- Compare answers side by side and verify every critical file, symbol, or contract claim directly in the repository.
- Drop unverified claims. Weight arguments on evidence, never majority vote.
- Preserve unique single-model catches: one verified invariant or failure mode from a single panelist outweighs a 2–1
  majority.
- Decide once and record the chosen design and short rationale in the plan or PR notes (keeping coordinator rationale
  distinct from owner decisions).

## 4. Build and blind review handoff

- Delegate implementation and fixes to the active profile's `execute` role (Opus under `neon-opus`) in isolated
  worktrees with clear outcomes and the chosen design.
- Run **blind** PR reviews through `converge-pr` (using the Codex/T3 launcher, `profile: "neon-opus"` automatically
  runs parallel blind Opus and Astra reviews via `reviewPrimary` and `reviewRisky`). Pass only the diff, repo rules,
  and requested outcomes—never targeted review hints, panel transcripts, or builder rationale.
