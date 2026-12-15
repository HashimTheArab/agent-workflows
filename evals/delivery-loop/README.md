# What changed during review?

We replayed **18 merged PRs** from the first recorded review to the final reviewed commit.
Twelve changed during review. In seven, at least one assertion in the final checks failed on
the earlier code. In three others, the comparison broke before we could score it.

A concrete fix came from [gophertunnel #333](https://github.com/HashimTheArab/gophertunnel/pull/333).
A rejected record left the encoder at its nesting limit. The next valid record failed too.
The same two-record sequence passed after review.

Review also missed a bug. [Agent Workflows #35](https://github.com/HashimTheArab/agent-workflows/pull/35)
passed its own checks. A later integration check from [#38](https://github.com/HashimTheArab/agent-workflows/pull/38)
still failed on that reviewed commit when the shell had an alias for a helper name. It passed on #38.
We selected this example after inspecting the history.

## Replay results

Both versions completed their own selected checks on all 18 PRs. We also swapped the test files in both
directions. **Forward** runs the final checks on the first code. **Reverse** runs the first
checks on the final code. An assertion can reflect a changed expectation. A build or harness
error is inconclusive. [Exact commits and round counts](cases.tsv) are pinned.

| PR | Forward | Reverse | What differed |
| --- | --- | --- | --- |
| [Agent Workflows 27](https://github.com/HashimTheArab/agent-workflows/pull/27) | Assertion | Assertion | A small change grows during fixes. The earlier test harness did not expect a recount. |
| [29](https://github.com/HashimTheArab/agent-workflows/pull/29) | Harness error | Assertion | The review record was missing in a narrow clone. The old test expected a branch name instead of a commit. |
| [32](https://github.com/HashimTheArab/agent-workflows/pull/32) | Assertion | Assertion | Size reports and the handling of refused rewrites changed. |
| [35](https://github.com/HashimTheArab/agent-workflows/pull/35) | Assertion | Pass | Which credentials Git tried and whether it fetched submodules changed. |
| [36](https://github.com/HashimTheArab/agent-workflows/pull/36) | Assertion | Pass | A move with a shared prefix counted as 15 changed lines instead of one. |
| [43](https://github.com/HashimTheArab/agent-workflows/pull/43) | Assertion | Pass | Concurrent callers after a crash and the error for missing Perl. |
| [58](https://github.com/HashimTheArab/agent-workflows/pull/58) | Same archive | Same archive | Both replayed the same 24 edits with the same scores. This runs each version's own scorer. |
| [gophertunnel 328](https://github.com/HashimTheArab/gophertunnel/pull/328) | Pass | Pass | The resource package tests stayed the same. |
| [329](https://github.com/HashimTheArab/gophertunnel/pull/329) | Build error | Assertion | A new check called a missing helper. The old tests expected earlier identification of a pack. |
| [333](https://github.com/HashimTheArab/gophertunnel/pull/333) | Assertion | Pass | Reusing the encoder or skipping the next record after an error. |
| [go-nethernet 27](https://github.com/HashimTheArab/go-nethernet/pull/27) | Build error | Build error | The tests inspect a map whose type changed. |
| [30](https://github.com/HashimTheArab/go-nethernet/pull/30) | Assertion | Build error | The first version kept a virtual adapter. The old test relied on a removed helper. |

Six PRs had identical first and final commits. Their checks ran twice as controls.
These were Agent Workflows [38](https://github.com/HashimTheArab/agent-workflows/pull/38)
and [44](https://github.com/HashimTheArab/agent-workflows/pull/44), gophertunnel
[313](https://github.com/HashimTheArab/gophertunnel/pull/313) and go-nethernet
[26](https://github.com/HashimTheArab/go-nethernet/pull/26), [31](https://github.com/HashimTheArab/go-nethernet/pull/31)
and [32](https://github.com/HashimTheArab/go-nethernet/pull/32).

## Blind comparison

At least three judges preferred the final version on **10 of 12** changed PRs.
On gophertunnel 328, three preferred the earlier, more explicit branches.
On go-nethernet 30, the judges split over consistent interface lookups versus
filtering additional virtual adapters.

Four fresh sessions saw the same randomly ordered diffs, with the final version
on each side six times. We omitted commit IDs, test files, docs and review records.
Each judge prioritized observable correctness and compatibility, then maintainability.
A is the minus side, B the plus side and T a tie or insufficient context.
These are opinions on excerpts. Two judges share a model family, and some model
families also participated in the original reviews.

| Case | PR | Final side | Opus 5.5 | GPT-6.3 Astra | Fable 5.2 | Gemini 4 Neon |
| ---: | --- | :---: | :---: | :---: | :---: | :---: |
| 1 | agent-workflows 32 | B | B | B | B | B |
| 2 | agent-workflows 58 | B | B | B | B | B |
| 3 | gophertunnel 333 | A | A | A | T | A |
| 4 | gophertunnel 328 | A | T | B | B | B |
| 5 | agent-workflows 36 | A | A | A | A | A |
| 6 | agent-workflows 27 | B | B | B | B | B |
| 7 | go-nethernet 30 | B | A | A | B | T |
| 8 | go-nethernet 27 | B | B | A | B | B |
| 9 | agent-workflows 35 | A | A | A | A | A |
| 10 | agent-workflows 43 | B | B | B | B | B |
| 11 | agent-workflows 29 | A | A | A | A | A |
| 12 | gophertunnel 329 | A | A | A | A | A |

To reconstruct a comparison in the relevant repository, set A and B to the
[pinned commits](cases.tsv) using the final side above. We stripped Git index lines.

```sh
git diff -U5 "$A" "$B" -- '*.js' '*.go' '*.py' ':!*_test.go' ':!scripts/test*.py' | sed '/^index /d'
```

## Scope

Of 59 PRs opened from December 1 through the December 15, 2026 snapshot and already merged
in these three public repositories, 21 recorded a first-round commit. We kept the 18 whose
`Clean head` matched the last PR commit. Six used one round, three used two and nine used
three. Historical token usage and review time were unavailable.

Selection favors completed reviews. Half the sample comes from this repository.
Authors and reviewers could change the checks alongside the code. The first review
can already include a size rewrite. These results describe the review stage only.
They cannot tell us what a single agent would have shipped or how often the loop
hands work back across all PRs.

## Reproduce one comparison

Inspect the [replay script](replay.sh) and the pinned code before running it. It downloads
and executes historical code. Use a disposable Linux environment without credentials.
We used Git 2.53, Go 1.27.3, Python 3.14.4, Node 24.22, jq, Perl and GNU awk. Local
network tests need a non-loopback interface. The archived edit benchmark needs bubblewrap
and util-linux. No model account is needed.

```sh
cd evals/delivery-loop
bash replay.sh gophertunnel 333
```

The script prints each exit status. Its own zero exit means the comparison finished.
Read the output to classify failures. With no changed test files it runs only the two native checks.
For the workflow PRs the historical integration suites exercise Git and shell commands
with simulated reviewers. PR 44 checks plugin validation only. For the Go PRs we ran the
affected packages or named groups of tests. Replay uses no model calls or live PRs.

To check the later miss, use the final #38 copy of `scripts/test_converge_pr.py`
on the final #35 code, then on the final #38 code. Run this from each checkout.

```sh
python3 -m unittest discover -s scripts -p test_converge_pr.py -k test_base_fetch_tries_gits_own_credentials_then_gh_alone
```
