# Judge Brief and Templates

## Judge brief

Fill every `{{field}}` and send the same text to each judge. Facts are neutral and sourced: brand tokens, which data is
synthetic, owner constraints. Leave out what changed, what you suspect and how earlier rounds went.

```text
You are an independent judge scoring a rendered UI. Other judges work separately; you will not see their answers.
Read-only: no edits, commits, comments, messages or delegation.

User and task: {{who uses this surface and what they come to do}}
Surface: {{routes or screens}}
Head: {{full SHA}}
Live head command: {{git ls-remote <remote> refs/heads/<branch>}}
Evidence: {{absolute path}} (manifest.json, report.json and every PNG listed in the manifest)
Before: {{absolute path to the old version's captures, or "none: new surface"}}
Source: {{absolute path to a read-only checkout at Head}}
Facts: {{each with its source, or "none"}}
Rubric: {{absolute path to rubric.md}}

1. Run the live head command. Return INVALID if it or the manifest's head differs from Head, or if the manifest is
   marked dirty.
2. Read the rubric. Open every PNG in the manifest as an image, fold captures first. Reading HTML or CSS does not
   count. Return INVALID if you cannot view images.
3. From the pixels alone, do the user's task in each state. Note where you hesitate, misread or cannot continue.
4. Check H1-H13 one by one, then score the five categories. Use the source only to confirm a cause and to check
   H4, H5 and H12.
5. Run the live head command again. Return INVALID if it moved.

Score what is there, not the effort behind it. Report no defect you cannot point to, and hide none you can.
Return only the output below, with every row filled.
```

## Required output

```markdown
VERDICT: PASS | FAIL | INVALID (reason)
Score: XX/100
Head: <SHA at start> / <SHA at end>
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
| ... one row each through H13 | | |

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

Final head: <SHA>. Browser gate: <result>. CI: <result>.
```
