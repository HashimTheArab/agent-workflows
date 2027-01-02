---
name: funnel-turnaround
description: Use when diagnosing and fixing a broken paid-acquisition, landing, onboarding, trial or checkout funnel end-to-end. Sequences live capture, blind cold read, research, standards review, visual scoring and a validation contract under one turn cap.
---

# Funnel Turnaround

Fix a broken acquisition-to-activation funnel in strict evidence order without letting metrics bias first impressions
or letting multi-stage reviews burn unbounded turns. Load each specialist skill only when its phase begins; do not
duplicate their rules here.

- Solo code PRs belong to `delivery-loop`.
- Standalone research, one-shot reviews, or visual polish on one screen belong directly to `best-practice-research`,
  `review-against-standards`, or `visual-ui-scoring-loop`.

## Hard budget and seats

- **Global cap: 18 delegated turns total** across all phases (owner approval required to exceed). Stop at the cap and
  hand the owner open items with captures — never lower a pass bar or drop a state.
- **Core gating panel:** three distinct families from `roles.panel` in `models.json` (Opus, Astra, Neon), respecting
  any active model allowlist.
- **Taste seat (`roles.taste`, optional, non-gating):** runs on Phase 0 and at most one copy/visual pass. Returns at
  most five unscored notes (region + concrete replacement). Never scores, never vetoes, and never triggers a round.
- **Wildcard seat (`roles.wildcard`, opt-in only):** skip by default. Run once on Phase 0 only when the owner asks for
  contrarian framing; never gates facts or UI.
- **Prototype boundary:** throwaway mockups or static prototypes get the browser gate and one standards review, never
  the 90-point `visual-ui-scoring-loop` (reserve that for the real production build).

## Phase 0. Live evidence and blind cold read (0–4 turns)

1. **Capture solo first:** inspect the live funnel directly before reading opinions — real HTTP redirect chains
   (click-ID survival), payload bytes, console/webview errors, and headless screenshots at desktop, standard mobile,
   and real short in-app webview viewports (`390×677`, `402×383`).
2. **Information barrier:** load `review-against-standards` and run its Stage 1 **Phase 0 Blind Cold Read** (3–4 turns:
   two core families + optional `roles.taste` + opt-in `roles.wildcard`). Send ONLY the entry context (ads/store
   listing/referrer) and live screenshots. Withhold all funnel analytics, drop-off numbers, and owner complaints so
   expectation clashes and trust cliffs surface unaided.

## Phase 1. Ground-truth diagnosis and research (0–3 turns)

1. Combine live captures, blind cold-read hypotheses, and actual funnel/analytics data to rank bottlenecks from
   downstream to upstream (fixing upstream alone relocates the cliff).
2. If ad-platform policies, attribution/CAPI mechanics, legal/payment rules, or pricing/trial decisions are contested
   or version-sensitive, load `best-practice-research` (3 panelists max from `roles.panel`; skip the panel if direct
   primary-source lookups settle the facts).
3. Freeze a **fact sheet** (quoted, dated sources) and a **standards bar** (Measured, Sourced, Predicted, Taste).

## Phase 2. Build the turnaround package (0 turns)

Produce only the artifacts the task needs:
- **Turnaround playbook:** ranked diagnosis, engineering/measurement fixes, policy-clean creative/channel reset, offer
  and journey redesign, rejected alternatives, and a **frozen validation contract** (pre-spend QA gate, single-channel
  budget, mutually exclusive ordered `Stop → Pass → Inconclusive` thresholds, and hard stops).
- **UI changes or prototype:** implement the redesigned screens and pass the browser gate (including short webview
  `viewports` and interactive state transitions) before spending any judge tokens.

## Phase 3. Standards review of the playbook and offer (3–5 turns)

Load `review-against-standards` and run one blind review against the frozen bar and fact sheet (up to 3 core judges +
optional `roles.taste` if not already used on the copy). Fix all verified `Fix` items in one batch, then verify the
delta with **one** cross-family judge. A second full round requires explicit owner approval.

## Phase 4. Visual UI scoring on production builds (0 or 6–7 turns)

When shipping real production UI (not a static prototype), load `visual-ui-scoring-loop` after the browser gate and
state-transition checklist pass. Run `roles.panel` (3 gating judges) for at most two rounds inside the global 18-turn
cap (plus one optional unscored `roles.taste` pass if budget allows). Hand any remaining open items to the owner.

## Handoff

Deliver the playbook, verified artifacts, blind scoreboard (never averaged), open Predicted/Taste decisions for the
owner, and the validation contract — noting that craft scores prove readiness to test, not real-world conversion.
