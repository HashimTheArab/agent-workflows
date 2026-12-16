# Solo agent or delivery loop?

**Solo passed 5 of 6 tasks. The loop passed 4 of 6.** Four pairs passed both ways.
Both missed positional help. Review turned a pass into a failure on automatic help.
All 12 final versions passed their own visible checks.

| Click change | Solo | Loop draft | Loop final | Review stopped at |
| --- | --- | --- | --- | --- |
| Multi-value defaults | Pass | Pass | Pass | Round limit |
| Positional help | Fail | Fail | Fail | Round limit |
| Automatic help name | Pass | Pass | Fail | Round limit |
| Echoed control bytes | Pass | Pass | Pass | Invalid revert record |
| Runner context settings | Pass | Pass | Pass | Invalid revert record |
| Command suggestions | Pass | Pass | Pass | Invalid revert record |

**None of the six loop runs declared the result ready.** Three reached round three
with unresolved findings. In the other three, the second fixer pushed a change but
did not name a valid earlier fix it had reverted. The [runner stopped](../../plugins/engineering-workflows/workflows/converge-pr.js#L356)
before verifying those commits. We scored the last pushed source in every case.
The solo arm had no readiness check.

| Cost across six tasks | Solo | Loop |
| --- | ---: | ---: |
| Median active time per task | 2 min 6 s | 20 min 26 s |
| CLI sessions | 6 | 82 |
| Input tokens including cache reads | 2,834,624 | 30,989,828 |
| Output tokens | 23,287 | 328,796 |
| Source lines added plus deleted | 247 | 677 |

The loop drafts changed 204 source lines. Stdin echo grew from 26 to 321 during review.
Input includes 2,667,731 solo and 28,484,169 loop cache reads. Sessions can span multiple
requests. Token totals combine provider reports and do not measure spend.

## Where the checks disagreed

- **Positional help.** Both arms returned `None` for an explicitly empty help string.
  Click's reference tests expected `""`.
- **Automatic help.** Both builders reserved `_click_default_help` even in introspection,
  as requested. A reviewer flagged compatibility with callers expecting `help`. A fixer
  restored `help` in ordinary cases and changed the visible test to match. The result
  passed 799 visible checks but failed six upstream checks.
- **Multi-value defaults.** A review finding led us to try an unscored example.
  One command used `ctx.invoke` to call another with a two-integer option set
  to `"3 4"` in `default_map`. Solo, the loop draft and upstream rejected the string.
  The reviewed version printed `3,4`.

## What we compared

We [froze the protocol and requests](https://github.com/HashimTheArab/agent-workflows/tree/6c533f885fcff76c9c49d2f63258a000804551a6/evals/solo-vs-loop)
before collection. Both builders got the same fresh [Click](https://github.com/pallets/click)
parent tree, request and test command. We scored only their source against the selected
upstream test modules, withheld from both. All non-skipped checks had to pass.

Both used Codex CLI 0.177.4 with GPT-6.3 Astra at high effort. Solo tested and revised
in one session. The loop added two independent designs, delivery-loop instructions and
[converge-pr](https://github.com/HashimTheArab/agent-workflows/blob/4af5bb833e1566e8d78284aa95429b891f02b746/scripts/converge-pr.js)
with Claude Opus 5.5 reviewing real diffs. We used local Git remotes and simulated PR
metadata. We excluded bots, hosted CI, merge and deployment.

We submitted tasks in the planned order to three workers. Start order could differ.
Review ran separately with up to three workers. Active time adds design, build and
review, excluding the queue between build and review. Workers shared resources.

## Replay offline

Inspect the [six paired records](results.jsonl) and upstream code before running them
in a disposable environment without credentials. Prepare a full Click clone, Python
3.14, pytest 9.2.0, Git and tar. From this directory, run offline with no model access.

```sh
python3 replay.py /path/to/local/click
```

Replay checks that the base passes its tests, fails upstream tests and the reference
passes them. For all 18 versions it compares exact failure names and pass and skip
counts against the archive, first with each agent's editable tests, then with upstream
tests. We reproduced the scores on macOS and Linux. [Click license](CLICK-LICENSE.txt)

## Limits

One run per arm on six related tasks cannot establish a general win rate. We wrote the
requests after inspecting public changes that could appear in training data. Tests can
enforce an exact string and miss an edge case. The comparison cannot separate extra
inference, reviewer choice and workflow instructions.
