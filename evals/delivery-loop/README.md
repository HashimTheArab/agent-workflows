# What changed during review?

We replayed **18 merged PRs** from the first recorded review to the final reviewed commit.
Twelve changed during review. In seven, at least one assertion in the final checks failed on
the earlier code. In three others, the comparison broke before we could score it.

Review also missed a bug. [Agent Workflows #35](https://github.com/HashimTheArab/agent-workflows/pull/35)
passed its own checks. A later integration check from [#38](https://github.com/HashimTheArab/agent-workflows/pull/38)
still failed on that reviewed commit when the shell had an alias for a helper name. It passed on #38.
We selected this example after inspecting the history.

## Replay results

Both versions passed their own selected checks on all 18 PRs. The [case records](cases.tsv)
link each PR to its commits, round count and results. Ten PRs changed test files, which we
swapped in both directions. **Forward** runs the final checks on the first code. **Reverse**
runs the first checks on the final code. An assertion can reflect a changed expectation.
A build or harness error is inconclusive.

Six PRs had identical first and final commits. Their checks ran twice as controls.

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

The [case records](cases.tsv) list each judge's vote. To reconstruct a comparison in the
relevant repository, set A and B to the pinned commits according to the final side.
We stripped Git index lines.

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
