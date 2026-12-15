# Does simplify-diff make the next change easier?

In 12 pairs, **both versions preserved current behavior 12 times**. After a schema change,
11 plain edits and 12 skill edits passed. One pair differed. These four small Python CLIs
give little evidence of a general correctness advantage.

| Across 12 edits per group | Plain prompt | With simplify-diff |
| --- | ---: | ---: |
| Passed current and changed inputs | 11 | 12 |
| Total lines in edited programs, including comments and blanks | 332 | 294 |
| Input tokens including cache reads and writes | 145,199 | 181,351 |
| Output tokens | 11,074 | 10,319 |
| Median elapsed seconds per session | 8.33 | 7.77 |

The skill used more input context. Shorter files alone tell us little about maintainability.
Sessions ran concurrently, so elapsed time includes any contention. Token counts come from
Claude Code usage, with no conversion to dollars.

## What happened

Each pair started with the same two files. After the edit, we ran the program through
stdin and compared its CSV cells or JSON output, then changed only the separately shipped
domain module and repeated the check. Both groups got the same maintenance request.
Neither saw the checks or the upcoming change.

| Task | Change after the edit | Plain | Skill |
| --- | --- | ---: | ---: |
| [Order export](export/app.py) | Include a new public column and omit a private one | 3/3 | 3/3 |
| [Worker settings](settings/app.py) | Default and validate a new setting | 3/3 | 3/3 |
| [Partner receipt](receipt/app.py) | Keep an internal risk score out of the frozen format | 3/3 | 3/3 |
| [Warehouse replay](replay/app.py) | Read old snapshots, persist new fields and keep carrier notices stable | 2/3 | 3/3 |

We added warehouse replay **after seeing the first nine pairs tie**. In its first plain
run, the restore step named three optional fields explicitly. Loading a saved quote with
ID `Q` silently replaced it with an empty string. The paired edit derived the field list
from the record type. The other two plain edits also passed. Inspect both first attempts
with `jq -r 'select(.task=="replay" and .trial==1) | .arm, .source' results.jsonl`.

## Reproduce

On Linux with Python 3.10+, util-linux, bubblewrap and unprivileged user namespaces,
run from this directory. Replay executes the [24 archived programs](results.jsonl)
offline in disposable sandboxes. It needs no model account. Review any new archive
before running it. A failed model check is a measurement and appears as `False`.

```sh
python3 run.py results.jsonl
```

To collect fresh results, sign in to Claude Code first. This command uses quota for
24 live sessions, two at once. Keep the output outside the repository.

```sh
python3 run.py --collect /tmp/new-results.jsonl
```

Collected 2026-12-15 with Claude Code 2.1.332, `claude-sonnet-5-5` at medium effort,
and Python 3.14.4. [The runner](run.py) starts fresh sessions with only Read,
Write and Edit. Safe mode disables user customizations. Only the skill arm appends the
[skill text at 778796c](https://github.com/HashimTheArab/agent-workflows/blob/778796cc5a24056122a84f58712a405c3a23026d/plugins/engineering-workflows/skills/simplify-diff/SKILL.md)
to the prompt. A fresh collection uses the local skill. This isolates the instructions.
Plugin discovery, other models, real production changes and the full review loop remain unmeasured.

The live CLI approach follows [Superpowers](https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/tests/claude-code/README.md).
The paired baseline follows [Anthropic's skill creator](https://github.com/anthropics/skills/blob/c82f95bc9d46711013adb11f692bcd915f559ce0/skills/skill-creator/SKILL.md).
