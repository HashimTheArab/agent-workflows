# Visual UI Rubric

Send this file to every judge unchanged. Judge what the PNGs show; use source only to confirm a cause.

## Hard bans

Any violation fails the surface whatever its score. It is at least **P1**, and **P0** when it hides or corrupts money,
compliance, privacy or safety state.

**Trust and safety.** These always apply. No project standard overrides them.

| ID | Banned | Required instead |
| --- | --- | --- |
| **H2** | Toasts for blocking errors, or a blind retry after an unknown outcome | Keep the input and show the error inline beside its cause with a way to recover. Tell rejected, pending, unknown and confirmed apart. Toasts confirm success only |
| **H8** | An unconfirmed result shown as done, cached data with no time, or a malformed time shown as fresh (`Invalid Date`, `NaN ago`, 1970, the future) | Say pending until confirmed. Show `Updated 9:41`, with the date when it is not today. A bad timestamp reads as unknown |
| **H10** | Dark patterns: pre-ticked extras, hidden renewal or trial terms, false urgency, a buried exit, an unexplained permission prompt | Extras off by default; price, period and renewal beside the pay button; the reason before the prompt |
| **H11** | Invented testimonials, logos, counts, ratings or scarcity, or sample data passed off as live or verified | Sourced proof, an example labeled as a sample, or nothing |
| **H12** | Real personal, health, child or credential data in captures, PR media, URLs or logs, or a cache shared across accounts | Synthetic fixtures, allowlisted URL parameters, and caches scoped to the account and cleared on sign-out |

**Defaults.** These apply unless the brief's Facts cite a written project standard that says otherwise.

| ID | Banned | Required instead |
| --- | --- | --- |
| **H1** | Competing primary actions, or equal-weight buttons for unequal choices | One filled primary action per view; secondary and exit actions as text or ghost. Red marks harm. A red brand may use its token for the primary action or data marks if destructive actions still look clearly different |
| **H3** | Status shown by color alone, or status text below WCAG AA contrast on its tint | A word, with an icon or shape, that still reads in grayscale. A tinted pill that does this is fine |
| **H6** | Decorative clutter or generic AI-slop that buries the real task (gratuitous glow/gradient backdrops, emoji as icons, stock avatars, filler three-icon grids, hype copy) | Purposeful content and brand craft. Intentional photography, color or texture is fine when it serves the product and keeps the fold clear; lists use hairline rows over walls of cards |
| **H7** | A standalone control under 48×48 CSS px on touch (48dp on Android, 44pt on iOS), or under 24×24 without WCAG 2.2 spacing for a mouse | Enlarge the control itself. A project standard may set 44px on touch, never less. Only links inside a sentence are exempt; metadata grids, footers, nav and skip links are not |
| **H9** | A sign-in wall before any value | A free result, sample workspace or real preview first |
| **H13** | Internal language: phase or version plans, pipeline stages, field names, spec or legal-memo wording | Short, true sentences in the user's words. Formal terms go in the terms, privacy page or a brief footnote |

**Style hygiene (P2 by default, not a hard-ban veto).** Deduct P2 (or P1 only when misalignment breaks scanning of money or tables); fix mechanically where linted:
- **H4 (Tokens):** Avoid adding raw hex colors or off-scale spacing outside token files; verify generated/inline SVG colors match tokens where possible.
- **H5 (Tabular figures):** Use `font-variant-numeric: tabular-nums` on prices, totals, counts, timers and numeric columns. Prose mentions alone do not fail the surface.

Mark a ban `n/a` only with a reason, such as H9 on a tool that is internal by design.

## Severity and correctness

- **P0**: money, compliance, privacy or safety state is wrong, missing or unreadable.
- **P1**: any hard ban, clipped or overlapping content, an unusable control, or a hard-to-see blocking error.
- **P2**: a real but minor departure from this rubric, with a concrete fix.
- **P3**: taste. Advice only.
- **Correctness** is separate from severity: `yes` for wrong behavior, facts, math or state, even at P2; `no` for style.
- An old defect keeps its severity.

## Score: 5 × 20 = 100

| Category | Full marks look like |
| --- | --- |
| **Typography & Hierarchy** | One obvious first read. Few sizes and weights. Body text at 16px. Money, deadlines and status never smaller or fainter than what surrounds them. Comfortable line lengths; no awkward wraps or cut-off headings |
| **Visual Craft & Taste** | Consistent spacing, alignment, radii, borders and icon weight. Restrained color with WCAG 2.2 AA contrast, 7:1 on money, deadlines and safety status. Letter-spaced caps and translucency used sparingly. Looks like this product, not a template |
| **Density & Scanability** | The user finds the answer within five seconds. Related items sit together. Numbers align right with units in headers. No dead zones, repeated facts or walls of cards |
| **Mobile & Responsive** | The 390px fold carries the primary value. Layouts reflow rather than shrink. Nothing overflows, clips or overlaps at any width. Long strings wrap; sticky bars leave room to read |
| **Interaction & Trust UX** | Labels say what happens. Empty, loading, partial, error and no-data states look different and offer a next step. Focus is visible. Source and freshness are clear, and nothing unverified looks verified |

- Start each category at 20. Deduct 10 per P0, 5 per P1, 2 per P2 and 0 per P3, down to 0. Deduct one root cause once,
  in the category it hurts most.
- Every deduction is a finding that names an exact PNG or file and a concrete fix. "Feels dated" is not a finding;
  "the three stat cards in `populated-light-390x844-fold.png` push the total below the fold; merge them into one
  row" is.
- Name the PNG that best supports each category's score, full marks included. Never raise a score for effort,
  improvement or a clean browser report, and never turn a taste note into a P2 to lower one.
- 90 or more means you would ship it today beside the best product in its category. 80–89 is solid but visibly
  unfinished. Below 70 needs a new layout, not polish.

`PASS` needs 0 P0, 0 P1, 0 hard-ban violations, 0 correctness defects **and** at least 90. A 95 with one P1 is `FAIL`.
