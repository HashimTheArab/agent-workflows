---
name: advisory-panel
description: Use ONCE before coding when a lead coordinator needs fast, read-only cross-family input on an architecture, data-ownership, or non-obvious design decision. Never use as a code-review sign-off gate.
---

# Advisory Panel (Design Only)

Run one read-only cross-family panel **before writing code** to stress-test risky architecture, data ownership, or sequencing choices.

- Code review and PR verification belong exclusively to `delivery-loop` (`codex-review` / `converge-pr`). **Never run multi-round unanimous code-review panels on diffs.**
- Proof-first risk checks on an existing diff belong to `blast-radius`.

## Authority & Candor

- The lead coordinator owns the decision (subject to owner approval for product trade-offs). Panelists are purely advisory: **no voting, no unanimous-approval requirement, no edits or delegations.**
- **No is an acceptable answer.** Panelists must challenge the premise, decline unnecessary abstractions, and say when an idea does not earn its place.

## 1. Frame a Neutral Brief

Give every panelist the exact same short brief:
- **Problem & non-goals**: the user problem, explicit non-goals, and hard invariants.
- **Code pointers**: exact `file:line` references to read.
- **Mandatory minimalist baseline**: every panelist must explicitly evaluate the **"Do nothing / Minimal surgical fix (~20–100 lines)"** option first, naming the exact concrete outcome that fails without a larger design.
- **Neutral framing**: omit the coordinator's leaning or preferred architecture.
- **Bounded output**: recommended option, what the minimal option fails on (with `file:line` proof), concrete risks, and rejected alternatives in one line each.

## 2. Run in Parallel & Synthesize on Evidence

- Launch distinct model families from `models.json` (`roles.panel`) in parallel in fresh read-only contexts. None sees another panelist's output.
- Verify every cited `file:line` claim directly in the repo before trusting it. Drop unverified claims.
- Weight on evidence, never majority vote. Preserve unique single-model catches.
- **Default to the smaller design** unless a larger design proves a concrete outcome the smaller one cannot meet.
- Record the chosen design in **Design notes** — **never copy implementation details into the PR's frozen Problem Contract (`outcomes`).**
