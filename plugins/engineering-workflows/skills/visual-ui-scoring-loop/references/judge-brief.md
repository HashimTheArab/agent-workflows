# Judge Brief and Templates

## Judge brief

Fill every `{{field}}` and send the same text to each judge. Facts are neutral and sourced: brand tokens, the project's
written design standard, which data is synthetic, owner constraints. Leave out what changed, what you suspect and how
earlier rounds went.

```text
You are an independent judge scoring a rendered UI. Other judges work separately; you will not see their answers.
Read-only: no edits, commits, comments, messages or delegation. Stay inside the packet: do not open Git history, pull
requests, or anything outside it.

User and task: {{who uses this surface and what they come to do}}
Surface: {{routes or screens}}
Head: {{full SHA}}
Live head: {{git ls-remote <remote URL> refs/pull/<number>/head}}
Packet: {{absolute path}} with evidence/ (PNGs, manifest.json, report.json, SHA256SUMS), rubric.md, HEAD_SHA and source/
H4 scan of changed files: {{"clean", or each hit as file:line with its value}}
Facts: {{each with its source, or "none"}}

1. Compare Head with HEAD_SHA, with `head` in evidence/manifest.json and, if you have network access, with the live head
   command; say so if you do not. In evidence/, run `sha256sum -c SHA256SUMS` (macOS: `shasum -a 256 -c SHA256SUMS`).
   Return INVALID on any mismatch, or if the manifest says it is dirty.
2. Read rubric.md. Open every PNG in the manifest as an image, fold captures first. Reading HTML or CSS does not
   count. Return INVALID if you cannot view images.
3. From the pixels alone, do the user's task in each state. Note where you hesitate, misread or cannot continue.
4. Read report.json. Judge each waiver and each undecided axe result yourself; a weak reason is a finding.
5. Check the hard bans (H1–H3, H6–H13) and style hygiene (H4, H5) one by one, then score the five categories. Use
   source only to confirm a cause and to check H5 and H12. For H4, confirm the hits listed above.
6. Repeat step 1. Return INVALID if the head moved.

Score what is there, not the effort behind it. Report no defect you cannot point to, and hide none you can.
Return only the output below, with every row filled.
```

## Required output

```markdown
VERDICT: PASS | FAIL | INVALID (reason)
Score: XX/100
Head: <SHA at start> / <SHA at end> (live, or packet only)
Checksums: <all match, or which do not>
PNGs opened: <n> of <n in manifest>

| Category | Score /20 | Deductions | Best evidence |
| --- | --- | --- | --- |
| Typography & Hierarchy | 18 | F2 -2 | populated-light-1440x900-fold.png |
| Visual Craft & Taste | | | |
| Density & Scanability | | | |
| Mobile & Responsive | | | |
| Interaction & Trust UX | | | |

| Ban | Result | Evidence |
| --- | --- | --- |
| H1 | pass, FAIL (F1) or n/a | PNG or file:line, or the reason for n/a |
| ... one row each for hard bans (H1–H3, H6–H13); note H4/H5 hygiene hits in Findings | | |

| Finding | Severity | Correctness | Screenshot or File | Concrete Fix |
| --- | --- | --- | --- | --- |
| F1: what is wrong and who it hurts | P0-P3 | yes or no | exact PNG and region, or file:line | the smallest change that fixes it |
```

With no findings, write `No findings` under the last header.

## Polish checklist

The coordinator writes one per round. Every finding from every judge maps to a row here.

```markdown
| # | Fix | Raised by | Severity | Correctness | Evidence | Regression check | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | one concrete change | Opus F1, Neon F3 | P1 | no | PNG or file:line | test or gate state, or why none fits | Fixed in <SHA>, Rejected (evidence) or Owner |
```

## Scoreboard

For the PR body. Each cell is the score, then P0/P1/bans/correctness counts.

```markdown
| Judge | Round 1 | Round 2 | Final |
| --- | --- | --- | --- |
| <family> | 82 (0/2/1/1) | 91 (0/0/0/1) | 94 (0/0/0/0) PASS |

Scored head: <SHA>. Final head: <SHA, and why the scores carry if it differs>. Browser gate: <result>. CI: <result>.
```
