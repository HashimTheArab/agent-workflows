# Does simplify-diff make the next change easier?

All 24 edits passed the current checks. After a schema change, **11 of 12 plain edits
and 12 of 12 skill edits passed**. One difference in four small Python CLIs gives
little evidence of a general advantage.

Each pair got the same files and [maintenance request](run.py). Only the skill arm
also got the [skill text at 778796c](https://github.com/HashimTheArab/agent-workflows/blob/778796cc5a24056122a84f58712a405c3a23026d/plugins/engineering-workflows/skills/simplify-diff/SKILL.md).
Neither saw the checks or the change to the separately shipped domain module.

We added [warehouse replay](replay/app.py) **after the first nine pairs tied** on
[export](export/app.py), [settings](settings/app.py) and [receipts](receipt/app.py).
The first plain replay edit restored a fixed list of fields and lost the saved
quote ID `Q`. Its paired edit derived the fields from the record type and kept the ID.

## Inspect and replay

Review the [archived programs](results.jsonl) before executing them. From this
directory, inspect the differing pair with jq and replay all 24 edits offline on
Linux with Python 3.10+, util-linux, bubblewrap and unprivileged user namespaces.

```sh
jq -r 'select(.task=="replay" and .trial==1) | .arm, .source' results.jsonl
python3 run.py results.jsonl
```

Replay marks a failed set of checks as `False` and summarizes lines, token usage and
timing. We added malformed receipt inputs after collection. The archived sessions
ran in concurrent pairs on 2026-12-15 with Claude Code
2.1.332, `claude-sonnet-5-5` at medium effort and Python 3.14.4.

## Collect fresh pairs

Sign in to Claude Code first. Collection uses quota for 24 sequential sessions
with safe mode and only Read, Write and Edit. It uses the local skill. Keep the
new archive outside the repository and review it before running replay separately.

```sh
python3 run.py --collect /tmp/new-results.jsonl
```

The live CLI approach follows [Superpowers](https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/tests/claude-code/README.md).
The paired baseline follows [Anthropic's skill creator](https://github.com/anthropics/skills/blob/c82f95bc9d46711013adb11f692bcd915f559ce0/skills/skill-creator/SKILL.md).
