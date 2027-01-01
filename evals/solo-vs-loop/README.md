# Solo agent or delivery loop?

**On 0.18.0 the loop passed 6 of 6 tasks and solo passed 5 of 6.** On December 15 the loop
passed 4 and solo passed 5. One run per arm on six tasks cannot show that either wins in general.

| Click change | Solo | Loop draft | Loop final | Review ended |
| --- | --- | --- | --- | --- |
| Multi-value defaults | Pass | Pass | Pass | Ready |
| Positional help | Fail | Pass | Pass | Ready |
| Automatic help name | Pass | Pass | Pass | Ready |
| Echoed control bytes | Pass | Pass | Pass | Handed back |
| Runner context settings | Pass | Pass | Pass | Ready |
| Command suggestions | Pass | Pass | Pass | Ready |

Solo returned `None` for an explicitly empty argument help string where Click expects `""`.
On echoed control bytes, two local fixes failed verification. The loop handed back without
publishing them, so its final version is its draft.

| Six tasks | Solo, Dec 15 | Loop, Dec 15 | Solo, Dec 31 | Loop, Dec 31 |
| --- | ---: | ---: | ---: | ---: |
| Passed | 5 | 4 | 5 | 6 |
| Declared ready | | 0 | | 5 |
| Passing drafts that review broke | | 1 | | 0 |
| Median active time per task | 2 min 6 s | 20 min 26 s | 2 min 45 s | 9 min 54 s |
| CLI sessions | 6 | 82 | 6 | 49 |
| Input tokens including cache reads | 2,834,624 | 30,989,828 | 3,464,070 | 8,998,870 |
| Output tokens | 23,287 | 328,796 | 28,010 | 221,207 |
| Source lines added plus deleted | 247 | 677 | 240 | 328 |

## What did review add?

**Nothing the held-out tests could see.** All six drafts passed before review. The lead over solo
came from the draft, on one test, and may be luck.

Review did fix five distinct cases in four tasks. We ran its [regression tests](regression.py) on the other versions:

| Regression test | Solo | Loop draft | Loop final | Upstream |
| --- | --- | --- | --- | --- |
| Mapped defaults in prompts | Partial | Fail | Pass | Fail |
| Mapped defaults through `ctx.invoke` | Pass | Fail | Pass | Fail |
| Argument classes that set `help` themselves | Fail | Fail | Pass | Fail |
| Help flags overridden for one call | Fail | Fail | Pass | Fail |
| Custom `Context.fail` on unknown commands | Fail | Fail | Pass | Fail |

Solo is partial on prompts because it accepts the mapped default and returns the right value, but shows it as
`Item [['a', 'b']]:` where the test expects `Item [a b]:`. With a confirmation prompt, it fails.

The reviewed version passes by construction, since the loop wrote these tests. Click's own change
fails all five, so they are edge cases its maintainers shipped, or behavior they may not want.

## What we compared

The tasks, requests, held-out scoring, builder model and three workers match the
[protocol frozen for December 15](https://github.com/HashimTheArab/agent-workflows/tree/6c533f885fcff76c9c49d2f63258a000804551a6/evals/solo-vs-loop).
The [rerun rules](protocol-2026-12-31.md) were fixed before collection. No run was repeated.
Both builders used GPT-6.3 Astra at high effort and got the same fresh
[Click](https://github.com/pallets/click) tree, request and test command. We scored only their source
against upstream tests withheld from both.

The loop ran [7d63b52](https://github.com/HashimTheArab/agent-workflows/tree/7d63b52): a contract
and design note, an Opus approach check, the build, then `converge-pr` with `deep: true`. GPT-6.2 Sol
reviewed. Claude Opus 5.6 did the extra review, judging, fixes and verification.

Besides the workflow, three things changed since December 15:

- Codex CLI 0.180.0, Claude Code 2.1.358 and new model roles. In December Opus 5.5 reviewed and Codex fixed.
- Agents ran in containers with no route to the internet. They reached models through a proxy.
- We rebuilt the runner, because the first was not kept. It emulates T3 for the Opus roles and GitHub with
  one PR, no bots and no checks.

So the gain is not all from the workflow. Active time adds design, build and review, excluding queues.
Token totals combine provider reports and do not measure spend. We could not recheck how December's lost
collector counted resumed sessions.

## Replay offline

Inspect the [records](results.jsonl) and upstream code before running them in a disposable environment
without credentials. Prepare a full Click clone, Python 3.14, pytest 9.2.0, Git and tar.

```sh
python3 replay.py /path/to/click                             # December 31
python3 replay.py /path/to/click results-2026-12-15.jsonl
```

Replay checks that each base passes its tests and fails upstream's, then compares exact failures and
counts for all 18 versions, with each agent's editable tests and with upstream tests.
[Click license](CLICK-LICENSE.txt)

`python3 regression.py /path/to/click` reproduces the regression table. Add `-v` to list each failure.

## Collect fresh runs

[collect.sh](runner/collect.sh) is a portable rewrite of the host-specific script that collected these results.
The agent steps are the same, except that it now clears unpushed files before recording the final version.
No published run had any. We tested the rewrite end to end on one solo task, so its loop arm and
three-worker queue are untested. Try `ONLY="context loop"` before a full run, which starts about 55 paid
sessions and takes about 30 minutes.

It needs Linux, Docker, jq and an OpenAI and Anthropic compatible model proxy. Use a disposable host. Agents run
with seccomp and AppArmor off, can reach each other and may reach services on the host.

```sh
MODEL_PROXY=proxy.example:8317 EVAL_HOME=~/eval-home runner/collect.sh /path/to/click /tmp/new-runs
```

`EVAL_HOME` holds a Codex `config.toml` and a Claude Code `settings.json` that point at the proxy. Agents can
read both, so use limited credentials.

## Limits

The requests came from public changes that could appear in training data. Tests can enforce an exact string
and miss an edge case. The comparison cannot separate extra inference, reviewer choice and workflow
instructions.
