---
name: review-against-standards
description: Use when a concrete design, flow, copy, campaign, product rule or architecture proposal must be judged against agreed standards before adoption, or for a blind comparison of concrete alternatives. Not for research or code review.
---

# Review Against Standards

Judge a concrete result (a screen, flow, copy deck, campaign, name shortlist, product rule or architecture proposal)
against a written bar, with judges who cannot see each other, the builder's reasoning or the owner's leaning.
Choosing an approach belongs to `best-practice-research`. Code correctness and PR readiness belong to `delivery-loop`.
Polishing a rendered UI to a scored bar over several rounds belongs to `visual-ui-scoring-loop`.
Review only unless asked to change the result.

## Scale

- Skip when one direct check settles the question, or nothing a person sees, reads, decides or runs on changed.
  Honor an explicit request for independent judges.
- Small change to an existing result: run the direct checks, then one judge from a family other than the builder's
  only if a judgment remains.
- New or redesigned surface, launch copy, campaign, name shortlist, product rule or architecture proposal, or the
  owner asks: three judges from distinct families where the host offers them (two for a narrow comparison). Follow
  the host's delegation rules and any requested lineup.
- Do not run a research panel inside this review. If `best-practice-research` already ran a panel to establish the
  bar, reuse its verified sources, never its panelists or verdicts.
- A code PR still runs `converge-pr`. This review never counts as a round of it or adds one. The design sketches
  for a risky code change stay with `delivery-loop`.

## 1. Freeze the bar

Write the checks before building, or before opening the result. Never move a check to fit what you see.

- Find the bar in this order: the owner's words, the project's standards and decision records, platform rules.
  Trace each attributed decision to its source and flag conflicts. If nothing covers the result, get a sourced
  draft from `best-practice-research` and have the owner adopt it first. A peer's practice alone creates no rule.
- Name who relies on the result and the task they must do with it. Write at most eight decisive checks. Each
  **Measured** or **Sourced** check names its source, test conditions, observable result and failure rule:
  - **Measured**: a tool or direct check decides (contrast, narrow-width overflow, accessibility scan, budget,
    broken link, schema validator, load test).
  - **Sourced**: a published or owner-adopted rule, with its link or quote.
  - **Predicted**: an outcome only field data or user tests settle (conversion, retention, real load). Judges can
    flag the risk but cannot pass or block on it.
  - **Taste**: no source settles it. Keep out of pass/fail gating; only the owner decides.
- Write a fact sheet: every claim the result makes or rests on (prices, policies, people, capabilities, volumes,
  limits), each with its source quoted and dated. An unsourced fact is unverified and stays off the result.
- For comparisons, rank the outcomes up front and include the current version if keeping it is viable.

## 2. Gather the evidence

- Pin the version. Script every measured check and keep the output. A measured failure is already a finding;
  judges get the results and do not judge those items again.
- UI and flows: render each changed state at the widths, themes and languages the bar names, plus the rendered text.
- Copy and campaigns: the visible wording, metadata, disclosures and the actual terms behind each claim.
- Product rules and architecture: walk one representative case and one failure case through the proposal,
  including recovery. A walkthrough cannot prove runtime performance; mark that unknown.
- Compare alternatives under equal conditions.

## 3. Independent readings

- Use fresh read-only judges in parallel through the host's delegation tool, one model family each, at least one
  outside the builder's. With one family, each judge still takes the whole bar through a distinct lens (first-time
  user, the bar line by line, the facts); state plainly it was one model. Report missing families, broken isolation
  or missing modalities; never substitute silently.
- Every judge gets the same packet: the user and the task, the labeled checks, the fact sheet, the evidence and
  read access to the pinned version only (an export without git history, PR threads, builder notes or decision logs).
  Each takes the whole bar, not one dimension.
- Keep out: builder notes and rationale, earlier reviews, the owner's leaning or complaints, rejected options and
  their history, author names, leading filenames, your diagnosis and any working name or motif under review. Pass
  an owner direction as a constraint, never as a view to agree with. Reread the packet and strip any leak.
- Give alternatives neutral labels in a varied order.
- Use a two-stage packet for first impressions, naming, or **Phase 0 Blind Cold Reads** of live user journeys (such as
  ad → landing → onboarding). Stage 1 sends only the candidate artifact or live entry assets + captures — with zero
  analytics, funnel numbers, owner complaints, task framing, or checks — to record unaided comprehension, expectation
  clashes, and felt friction before confirmation bias sets in. Stage 2 sends the full packet.
- An optional Taste critic (`roles.taste` in `models.json`, when available) may join Stage 1 or the review pass to
  return a separate, unscored, word-capped Taste list (copy, voice, hierarchy, felt friction). Taste notes go to the
  owner and never gate pass/fail.
- Each judge does the core task first, then returns under a word cap: met, failed or unknown for every Sourced check,
  with evidence (screenshot region, URL and selector, file and line, walkthrough step); fact-sheet contradictions;
  Predicted risk notes; for each failure, what breaks, effect and smallest fix; unverified items; Taste notes separately
  and unscored. Allow no findings or a tie. No numeric scores. A pass without evidence counts as unknown. No edits,
  posting or further delegation.

## 4. Decide

- Reproduce each material finding and open every source it cites. Drop what does not hold and say so. Judges who
  read the same sources count as one view. A verified finding from one judge stands against the rest. Settle on
  evidence, never by vote.
- Each **Measured** or **Sourced** check ends met, failed or unknown. A failed check fails the result; an unknown
  one blocks a pass (name the cheapest check that would settle it). **Predicted** and **Taste** items go to the
  owner and never pass or block.
- Give each finding one verdict:
  - **Fix**: a failed Measured or Sourced check, or a false or unverified claim.
  - **Reject**: with the evidence.
  - **Owner**: Taste, a Predicted outcome to bet on, or a conflict between owner constraints.
  - **Later**: real, but outside this result.
  - Drop nits that violate no Measured or Sourced check and have no effect on the user.
- When Taste carries most findings, the bar is too thin. Strengthen it with owner approval for a subsequent review;
  do not add judges or move frozen checks mid-review.
- For comparisons, recommend the strongest passing option on the ranked outcomes. Say when none passes or they tie.

## 5. Fix once

- If authorized, fix every Fix in one pass. Rebuild, rerun every measured check, and repeat the affected Sourced
  checks, walkthroughs, fact-sheet checks and adjacent cases on the new version.
- Where direct checks cannot settle a fix, one judge from a family other than the builder's checks the new version
  against the Fix list plus any Sourced checks or fact-sheet claims the edits touched: each fix done, nothing
  nearby broken.
- A second round only on the owner's word. New ideas go to Later.

## 6. Report

- The verdict first, with the version: ready, or not ready and why.
- One row per check and finding: kind, who raised it, evidence, verdict, what changed.
- The judges who actually ran, their families, coverage limits and material dissent.
- At most three owner questions, each with options and the judges' views marked as taste or prediction. Record a
  preference in the standard as a rule when the owner makes it binding, so the next review can check it.
- What was not checked: real devices, screen readers, native readers, real users, production load. Model judges do
  not replace these where the bar requires them.
- Keep packets and raw judge output in ignored scratch. Only owner-approved rules enter the project's existing
  standard or decision record; no new record per review.
