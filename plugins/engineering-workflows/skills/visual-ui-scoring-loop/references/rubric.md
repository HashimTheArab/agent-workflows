# Visual UI Rubric

Send this file to every judge unchanged. Judge what the PNGs show; use source only to confirm a cause.

## Hard bans

Any violation fails the surface whatever its score. It is at least **P1**, and **P0** when it hides or corrupts money,
compliance, privacy or safety state.

| ID | Banned | Required instead |
| --- | --- | --- |
| **H1** | Competing primary actions, equal-weight buttons for unequal choices, or red as an ordinary accent | One filled primary action per view; secondary and exit actions as text or ghost. Red marks harm. A red brand may also use it for data marks, citing its token, never for a routine action |
| **H2** | Toasts for blocking errors, or a blind retry after an unknown outcome | Keep the input and show the error inline beside its cause with a way to recover. Tell rejected, pending, unknown and confirmed apart. Toasts confirm success only |
| **H3** | Status shown by color alone, or status text on a tint of its own color | A word, or an icon with a label, that still reads in grayscale |
| **H4** | Hex colors or arbitrary spacing outside the token files, including inline styles, SVGs and `<meta name="theme-color">` | Design tokens. Where a token cannot be referenced, generate the value from it or test that they match |
| **H5** | Prices, totals, counts or timers without tabular figures | `font-variant-numeric: tabular-nums` or the platform equivalent |
| **H6** | Empty decoration: glow or gradient heroes, glass panels, floating shapes, emoji as icons, stock avatars, generic three-icon grids, letter-spaced caps, everything in a card, hype copy | Real content. Lists as hairline rows; cards only for a standalone summary |
| **H7** | A standalone control under 48×48 CSS px (48dp on Android, 44pt on iOS) | Enlarge the control itself. Only links inside a sentence are exempt; metadata grids, footers, nav and skip links are not |
| **H8** | An unconfirmed result shown as done, cached data with no time, or a malformed time shown as fresh (`Invalid Date`, `NaN ago`, 1970, the future) | Say pending until confirmed. Show `Updated 9:41`, with the date when it is not today. A bad timestamp reads as unknown |
| **H9** | A sign-in wall before any value | A free result, sample workspace or real preview first |
| **H10** | Dark patterns: pre-ticked extras, hidden renewal or trial terms, false urgency, a buried exit, an unexplained permission prompt | Extras off by default; price, period and renewal beside the pay button; the reason before the prompt |
| **H11** | Invented testimonials, logos, counts, ratings or scarcity, or sample data passed off as live or verified | Sourced proof, an example labeled as a sample, or nothing |
| **H12** | Real personal, health, child or credential data in captures, PR media, URLs or logs, or a cache shared across accounts | Synthetic fixtures, allowlisted URL parameters, and caches scoped to the account and cleared on sign-out |
| **H13** | Internal language: phase or version plans, pipeline stages, field names, spec or legal-memo wording | Short, true sentences in the user's words. Formal terms go in the terms, privacy page or a brief footnote |

Mark a ban `n/a` only with a reason, such as H9 on a tool that is internal by design.

## Severity and correctness

- **P0**: money, compliance, privacy or safety state is wrong, missing or unreadable.
- **P1**: any hard ban, clipped or overlapping content, an unusable control, a hard-to-see blocking error, or a failed
  browser check.
- **P2**: a real but minor departure from this rubric.
- **P3**: taste.
- **Correctness** is separate from severity: `yes` for wrong behavior, facts, math or state, even at P2; `no` for style.
- An old defect keeps its severity. Appearing in the `before` captures does not excuse it.

## Score: 5 × 20 = 100

| Category | Full marks look like |
| --- | --- |
| **Typography & Hierarchy** | One obvious first read. Few sizes and weights. Body text at 16px. Money, deadlines and status never smaller or fainter than what surrounds them. Comfortable line lengths; no awkward wraps or cut-off headings |
| **Visual Craft & Taste** | Consistent spacing, alignment, radii, borders and icon weight. Restrained color with WCAG 2.2 AA contrast, 7:1 on money, deadlines and safety status. Looks like this product, not a template |
| **Density & Scanability** | The user finds the answer within five seconds. Related items sit together. Numbers align right with units in headers. No dead zones, repeated facts or walls of cards |
| **Mobile & Responsive** | The 390px fold carries the primary value. Layouts reflow rather than shrink. Nothing overflows, clips or overlaps at any width. Long strings wrap; sticky bars leave room to read |
| **Interaction & Trust UX** | Labels say what happens. Empty, loading, partial, error and no-data states look different and offer a next step. Focus is visible. Source and freshness are clear, and nothing unverified looks verified |

- Start each category at 20 and deduct at least 10 per P0, 5 per P1, 2 per P2 and 1 per P3, down to 0. Deduct one root
  cause once, in the category it hurts most.
- Every deduction is a finding that names an exact PNG or file and a concrete fix. "Feels dated" is not a finding;
  "the three stat cards in `populated-light-390x844-fold.png` push the total below the fold; merge them into one
  row" is.
- A category at 19 or 20 names the PNG that earns it. No finding is too small to list, and no score is raised for
  effort, improvement or a clean browser report.
- 90 or more means you would ship it today beside the best product in its category. 80–89 is solid but visibly
  unfinished. Below 70 needs a new layout, not polish.

`PASS` needs 0 P0, 0 P1, 0 hard-ban violations, 0 correctness defects and at least 90. Anything else is `FAIL`.
