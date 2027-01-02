---
name: visual-ui-scoring-loop
description: Use when a rendered web or app UI (new page, redesigned surface, full-site audit, flagship screen) must be captured, scored out of 100 by blind judges and polished until every judge passes. Not for logos, code review or one-shot reviews.
---

# Visual UI Scoring Loop

Capture the real UI, clear a browser gate, have three blind judges score the pixels, fix everything once, repeat.
Setup, commands and recipes: [execution](references/execution.md).

- One-shot judging of any other artifact belongs to `review-against-standards`.
- Code correctness and PR readiness belong to `delivery-loop`. This loop never counts as a `converge-pr` round.
- Logos, marks and app icons belong to `design-product-identity`.

## Pass bar

Visual acceptance needs all of this on one head SHA:

- **Every** judge returns 0 P0, 0 P1, 0 hard-ban violations, 0 correctness defects and at least 90/100. Never
  average: one judge short is a fail, and so is a 95 with an open P1.
- The browser gate and the repo's own build and tests are green. A native app meets the
  [native rows](references/execution.md#native-apps) instead of the browser gate.

## Scale

- **Run** for a new page, a redesigned surface, a full-site audit, or flagship marketing or product UI.
- **Skip** for refactors nobody can see and one-line copy edits. Run only the browser gate for a small visual fix.
- Split a full-site audit into surfaces. Each gets its own captures, scores and pass.

## 1. Capture and gate

Spend no judge tokens until this passes.

- Commit and push, then serve a production build of that commit with synthetic fixtures. Never capture real user data.
- Cover every state the surface has: default or empty, populated or live, edge (partial or withheld), error or
  failed, and no data. Add open dialogs and menus. Name any state that does not apply and why.
- Before Round 1, list the surface's key interactive transitions (back/reload, leave-and-return such as legal or OAuth,
  mode/consent toggles, scrolled sticky headers) and cover each with a gate `act`/`verify` state or state why it does
  not apply. Missing transitions cause avoidable extra rounds.
- Add stress states, marked `stress: true`: a 64-character unbroken identifier, names that collide once truncated,
  null, malformed and future timestamps, zero and very large values, a slow refresh, and a refresh that fails after a
  good load. The gate checks them; judges see one only when it needs a person's eye. At least one state stays core.
- For mobile surfaces opened in short in-app webviews (such as social ads), configure `viewports` (e.g. `390×677`,
  `402×383`) so the gate checks and captures short folds and height breakpoints alongside `390×844` and `1440×900`.
- Run `node <this skill>/scripts/ui-gate.mjs <config>`. The header of [the script](scripts/ui-gate.mjs) documents the
  config. Exit 1 is a UI failure to fix; exit 2 means the run itself is invalid. Settle every warning, then open the PNGs
  yourself: a wrong fixture wastes the round.
- Capture the old version separately for the PR. Judges never see it.

| Check | Passes when |
| --- | --- |
| Captures | Every state has PNGs at 1440×900, 390×844, and any configured `viewports`: the fold, plus the full page when taller than the screen and no menu or modal covers it. Any other width that fails gets one too |
| Widths | Every check marked * holds at 320, 390, 640, 768, 1024, 1280, 1440 and both sides of every CSS breakpoint |
| Accessibility | Zero axe violations, and every result axe could not decide has a written disposition |
| Overflow * | `scrollWidth <= clientWidth` on the document |
| Text * | No text collides with unrelated text, sits under a fixed bar for good, or is cut off, other than by an ellipsis or line clamp |
| Targets * | Below 768px, emulating touch, every standalone control is at least 48×48px. From 768px it is 24×24px or spaced as WCAG 2.2 AA allows. Only links in a sentence are exempt, never metadata, footers, nav or skip links |
| Edge clicks * | `elementFromPoint` near all four corners and edges of each control returns that control |
| Keyboard * | Real `Tab` and `Shift+Tab` presses reach every control outside arrow-key widgets, never get stuck, show where focus is, and never leave it under a sticky bar |
| Layout shift * | CLS stays below 0.1 with API responses arriving 400ms late |
| Above the fold | At 390×844 and any configured `viewports`, the primary value is fully visible: no sliced digits, no ellipsis, nothing on top of it |
| Reduced motion | Nothing keeps moving under `prefers-reduced-motion` |
| Evidence | The tree stays clean on one commit, every fetch has a fixture, and no image or script is broken |

Breakpoints matter because a layout that starts at 1101px but needs 1258px overlaps at every width between, while
390px and 1440px look fine. Waive a check only for a deliberate design, with a reason; judges see every waiver.

## 2. Judge blind

- Use three gating judges from distinct model families that can view images: Opus, Astra and Gemini Neon by default
  (`roles.panel` in `models.json`), within any model allowlist. If a family is missing, say so and report the loop
  incomplete; never substitute silently.
- An optional Taste critic (`roles.taste` in `models.json`, when enabled on the host) may run once on Round 1 or the
  final pass with at most five unscored craft/copy notes (region + concrete replacement). It never scores, never joins
  the pass quorum, and cannot veto or force an extra round; factual defects it flags count only once verified.
- Give each judge a neutral [packet](references/execution.md#judge-packet) and the filled-in
  [brief](references/judge-brief.md) in a fresh read-only thread, all in parallel. The packet holds the core states,
  the gate report, the [rubric](references/rubric.md) and a source snapshot without Git data. Leave out builder notes,
  old captures, earlier scores, other verdicts, round numbers, branch names and hints about what changed.
- Check the live head before sending and after the last return. If it moved, discard the round and restart it with
  fresh evidence.
- A return is invalid if it names another SHA, skips a PNG or the checksums, deducts without evidence and a fix, or does not add up.
  Rerun that judge once with the same packet. After a second invalid return, treat the family as missing. Never rerun
  a valid return for a better score.

## 3. Fix once per round

- Wait for all three, then check each finding against the PNG and source. Merge duplicates by root cause and keep the
  highest severity. Reject a false finding with evidence. A real defect one judge caught stands against the rest.
- Resolve conflicts by hard ban first, then the user's task, then the product's own design system. Send a true
  product trade-off to the owner.
- Write one [polish checklist](references/judge-brief.md#polish-checklist). The builder closes every item, P2 included,
  and adds a regression test or gate state for each defect a machine can catch. P3 items are optional.
- Recapture **every** state on the new head, pass the gate again, and have all three families score it afresh.
- Never edit a judge's score or overrule its verdict. If a judge misread something, add the missing fact with its
  source to the next brief for all judges, worded neutrally.

## 4. Stop

- Stop at the pass bar. Remaining P2 and P3 items that are not correctness defects become follow-ups.
- Cap at three rounds. Take a fourth only when round three left concrete fixes and no product trade-off. From round
  two, stop early if the last fix pass closed none of the findings open before it.
- At the cap, hand the owner the open items with PNGs, options and each judge's view. Do not lower the bar, swap a
  judge or drop a state to pass.

## 5. Hand over

- Order: build and test gates, this loop, `converge-pr` (which writes the Review record), then final required CI and
  the Review record on the last head. Do not wait for the Review record before judging.
- Scores belong to the SHA that was judged. Carry them to a later head only if the change ships no UI or behavior
  (docs, CI, tests, comments), and the gate, tests and PNG hashes all come out the same there. Name both SHAs. Any
  other change, including a `converge-pr` fix, needs a new round.
- Embed before and after PNGs in the PR at desktop and mobile, with the main states. Label fixtures as sample data.
  Never present a mockup or synthetic value as live or verified.
- Add the [scoreboard](references/judge-brief.md#scoreboard) from round one to final, rejected findings with evidence,
  waivers, follow-ups, and what nobody checked: real devices, screen readers, real users.
- Follow the owner's merge and hold rules. A passing score does not authorize a merge.
