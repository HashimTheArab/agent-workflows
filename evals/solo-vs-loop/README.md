# Solo agent or delivery loop?

**Solo passed 5 of 6 tasks. The loop passed 4 of 6.** Four pairs passed both ways.
Both missed one task. On the only pair that differed, a review change broke a
requirement the first draft met. All 12 final versions passed their own visible checks.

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

The loop drafts changed 204 source lines before review. The largest expansion was
stdin echo, from 26 to 321 lines. Token counts combine providers' usage reports.
They are not a bill. Cache reads accounted for 2,667,731 solo and 28,484,169 loop input
tokens. A CLI session may make several model requests.

## Where the checks disagreed

- **Positional help.** Both arms returned `None` for an explicitly empty help string.
  The reference preserves `""`. The final versions still failed this check.
- **Automatic help.** The request reserved `_click_default_help`, including in
  introspection. Both drafts did that. A reviewer flagged compatibility with callers
  expecting `help`. A fixer restored that name in ordinary cases and changed the
  visible test to match. The reviewed branch passed 799 visible checks but failed six
  reference checks. The workflow handed the branch back.
- **Multi-value defaults.** We tried an extra example after seeing a reviewer finding.
  A command invoked another command with a configured pair. The solo version, loop
  draft and upstream fix all rejected the string. The reviewed code printed `3,4`.
  This example is outside the score.

<details>
<summary>Reproduce the extra example with each version on PYTHONPATH</summary>

```python
import click

@click.command()
@click.option("--point", nargs=2, type=int)
def render(point):
    click.echo(f"{point[0]},{point[1]}")

@click.command()
@click.pass_context
def preview(ctx):
    ctx.invoke(render)

preview(default_map={"render": {"point": "3 4"}})
```

</details>

## What we compared

We [froze the protocol and six requests](https://github.com/HashimTheArab/agent-workflows/tree/6c533f885fcff76c9c49d2f63258a000804551a6/evals/solo-vs-loop)
before collecting solutions. Each request describes a historical change to
[Click](https://github.com/pallets/click). Both sides got a fresh copy of the same
parent tree, its tests, the request and a command to run the affected modules.

Solo could test and revise its work in one session. The loop added two independent
design sketches, the delivery-loop instructions and the unmodified
[converge-pr runner](https://github.com/HashimTheArab/agent-workflows/blob/4af5bb833e1566e8d78284aa95429b891f02b746/scripts/converge-pr.js).
The harness committed each draft. Reviewers saw real Git diffs and fixes went to local
bare remotes. A local stand-in for GitHub served the request, current branch head,
review record and an empty bot feed. No bots, hosted CI, merge or deployment were tested.

We scored only the candidate source in a clean directory with Click's own tests from
the reference commit. The agents could edit their visible tests. Those edits never
changed the score. A task passes if all selected checks that run pass. We also scored
the draft before review and recorded whether the workflow declared the final head ready.

The builders used Codex CLI 0.177.4 with GPT-6.3 Astra at high effort. Claude Opus
5.5 reviewed changes independently in the loop. We submitted tasks in the planned order
to three concurrent workers. Start order could differ, including on the first pair.
Review ran separately with up to three workers. Elapsed time sums build (including
design) and review, excluding queue time between them. Runs shared resources.

## Replay the scores

Inspect the [archived source patches](results.jsonl) and upstream code before running
them in a disposable environment without credentials. With Python 3.14, pytest 9.2.0,
Git and tar, run from this directory. No model access is needed.

```sh
git clone --bare https://github.com/pallets/click.git /tmp/click.git
python3 replay.py /tmp/click.git
```

Use `--case names` to replay one pair. Each task first checks the base and reference
against their own suites and reproduces the failure on the base with the reference
tests. Replay checks the exact failed test names and pass and skip counts on each
candidate, first with the agent’s tests and then with the withheld tests.
We reproduced all 18 versions on macOS and Linux. The patch excerpts retain [Click's license](CLICK-LICENSE.txt).

## Limits

One run per arm on six related tasks cannot establish a general win rate. We wrote
the requests after inspecting the upstream changes. These public commits could occur in
training data. A reference test can check an exact string while missing a real edge case.
The comparison tests the workflow as a bundle. It cannot separate extra inference,
reviewer choice and workflow instructions.
