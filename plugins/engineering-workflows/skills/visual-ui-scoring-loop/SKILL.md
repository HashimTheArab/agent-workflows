---
name: visual-ui-scoring-loop
description: Use when a rendered web or app UI (new page, redesigned surface, full-site audit, flagship screen) must be captured, scored out of 100 by blind judges and polished until every judge passes. Not for logos, code review or one-shot reviews.
---

# Visual UI Scoring Loop

Capture the real UI, clear a browser gate, have three blind judges score the pixels, fix everything once, repeat.

- One-shot judging of any other artifact belongs to `review-against-standards`.
- Code correctness and PR readiness belong to `delivery-loop`. This loop never counts as a `converge-pr` round.
- Logos, marks and app icons belong to `design-product-identity`.

## Pass bar

All of it on one head SHA:

- **Every** judge returns 0 P0, 0 P1, 0 `H1`–`H13` violations, 0 correctness defects and a score of at least 90/100.
  Never average: one judge short is a fail.
- The browser gate and required CI are green.

## Scale

- **Run** for a new page, a redesigned surface, a full-site audit, or flagship marketing or product UI.
- **Skip** for refactors nobody can see and one-line copy edits. Run only the browser gate for a small visual fix.
- Split a full-site audit into surfaces. Each gets its own captures, scores and pass.

## 1. Capture and gate

Spend no judge tokens until this passes.

- Commit and push, then serve a production build of that commit with synthetic fixtures. Never capture real user data.
- Cover every state the surface has: default or empty, populated or live, edge (partial or withheld), error or
  failed, and no data. Add open dialogs and menus. Name any state that does not apply and why.
- Add stress states: a 64-character unbroken identifier, names that collide once truncated, null, malformed and
  future timestamps, zero and very large values, a slow refresh, and a refresh that fails after a good load.
- Write a config and run [the gate script](scripts/ui-gate.mjs), whose header documents every option:
  `node <this skill>/scripts/ui-gate.mjs ui-gate.config.mjs`. It writes PNGs, `manifest.json` (head SHA and file
  hashes) and `report.json`. Give each round its own ignored output directory.
- Capture the base commit first with the same states into `before/`, changing only selectors the old markup needs.
  Its failures are context, not blockers.
- A repo's own harness may replace the script only if it covers every row below. For a native app, use the
  platform's screenshot and accessibility tools for the same rows and say which could not run.

| Check | Passes when |
| --- | --- |
| Captures | Fold and full PNGs of every state at 1440×900 and 390×844 |
| Widths | Every check below marked * runs at 320, 390, 768, 1024, 1101, 1200, 1440 and both sides of every CSS breakpoint (599/600, 1280/1281) |
| Accessibility | Zero axe violations; undecided axe results checked by eye |
| Overflow * | `scrollWidth <= clientWidth` on the document |
| Touch targets * | Every standalone control is at least 48×48px. Only links inside a sentence are exempt, never metadata grids, footers, nav or skip links |
| Edge clicks * | `elementFromPoint` near all four corners and edges of each control returns that control |
| Layout shift * | CLS below 0.1 with API responses arriving 400ms late |
| Above the fold | At 390×844 the primary value is fully visible, with no sliced digits |
| Focus clearance * | Tabbing forward or back never leaves a control under a sticky bar: `focusedRect.top >= stickyHeader.bottom` |
| Reduced motion | Nothing keeps moving under `prefers-reduced-motion` |

The usual miss is the range just above a breakpoint: a desktop layout that starts at 1101px but needs 1258px overlaps
at every width between, while 1440px and 390px look fine. Open the PNGs yourself before sending them. A wrong
fixture or a half-loaded page wastes the round.

## 2. Judge blind

- Use at least three judges from distinct model families that can view images: Opus, Astra and Gemini Neon by default
  (`roles.panel` in `models.json`), within any model allowlist. Extra seats only add to these. If a
  family is missing, say so and report the loop incomplete; never substitute silently.
- Start a fresh read-only thread per judge, in parallel, every round. Send each the same filled-in
  [judge brief](references/judge-brief.md) and [rubric](references/rubric.md), and nothing else: no builder notes,
  earlier scores, checklists, other verdicts or hints about what changed.
- Reject a return as invalid if the head SHA moved or differs from the manifest, a PNG was not opened, a deduction
  has no evidence or fix, or the totals do not add up. Rerun that judge once with the same packet. Never rerun a
  valid return for a better score.

## 3. Fix once per round

- Wait for all three, then check each finding against the PNG and source. Merge duplicates by root cause and keep
  the highest severity. Reject a false finding with evidence. A real defect one judge caught stands against the rest.
- Resolve conflicts by hard ban first, then the user's task, then the product's own design system. Send a true
  product trade-off to the owner.
- Write one polish checklist from the [template](references/judge-brief.md#polish-checklist). The builder closes every
  item, P2 and P3 included, and adds a regression test or gate state for each defect a machine can catch.
- Recapture **every** state on the new head, pass the gate again, and have all three families score it afresh.
- Never edit a judge's score or overrule its verdict. If a judge misread something, add the missing fact with its
  source to the next packet for all judges, worded neutrally.

## 4. Stop

- Stop at the pass bar. Remaining P2 and P3 items that are not correctness defects become follow-ups.
- Cap at three rounds. Take a fourth only when round three left concrete fixes and no product trade-off. Stop early
  when a round closes no finding.
- At the cap, hand the owner the open items with PNGs, options and each judge's view. Do not lower the bar, swap a
  judge or drop a state to pass.
- Scores belong to their head. After a later commit, recapture: identical PNG hashes and a clean `H4`/`H5` source
  check carry the scores forward; anything else needs a new round. Finish this loop before `converge-pr`.

## 5. Present the PR

- Embed before and after PNGs at desktop and mobile, with the main states. Label fixtures as sample data. Never
  present a mockup or synthetic value as live or verified.
- Add the [scoreboard](references/judge-brief.md#scoreboard) from round one to final, with the judges that ran, the
  final SHA, gate and CI results, rejected findings with evidence, and follow-ups.
- Say what no judge checked: real devices, screen readers, real users.
- Follow the owner's merge and hold rules. A passing score does not authorize a merge.
