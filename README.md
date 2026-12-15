# Agent Workflows

A short delivery loop for coding agents, plus a few specialist skills, packaged as one plugin for Claude Code and
Codex. The plugin is content only: no hooks, MCP servers, daemons or injected `AGENTS.md`/`CLAUDE.md`.

## Skills

- `delivery-loop`: cut a change to done lines and an optional size budget, build the smallest version, run a blind size
  check, then at most three review rounds. Loads on ordinary coding tasks.
- `simplify-diff`: find the smallest correct version of an overgrown diff; the method behind the size check.
- `best-practice-research`: answer version-sensitive questions from primary sources, or run a panel of different models
  on how leading companies handle a design question and settle on one recommendation.
- `design-product-identity`: design and ship a product logo or app-icon family.
- `service-dashboard-design`: lay out and check an operational dashboard for a live service, with sourced rules.
- `macos-resource-triage`: find what is making a Mac hot or slow.

## Evidence

[Replay 12 paired Claude Code edits](evals/simplify-diff/README.md) with and without `simplify-diff`.
Both groups passed every current behavior check. After a schema change, 11 of 12 plain edits
and 12 of 12 skill edits passed. The archive includes every edited program.

## Workflows

The delivery loop chooses the runner for the current session. Claude Code runs `converge-pr` natively.
Codex runs [the Node entry point](scripts/converge-pr.js) from `~/.codex/.tmp/marketplaces/hashim-workflows`.
Both use [the same workflow](plugins/engineering-workflows/workflows/converge-pr.js).

| Role | Claude Code | Codex |
| --- | --- | --- |
| Size check, deep review, rewrite, fixes, closure and arbitration | Opus, high | GPT-6.3 Astra, high |
| Shell steps | Sonnet, low | Direct bash (Node) |
| Independent review | GPT-6.2 Sol, high | Opus 5.5, high |
| Independent review on a usage limit | Opus 5.5, high | GPT-6.3 Astra, high |

In Codex, pass the workflow arguments as JSON on stdin. For example, from a clean, pushed PR worktree
with a trusted gate command, replace the sample values with those for the change.

```bash
jq -n --arg wt "$PWD" '{wt: $wt, base: "main", pr: 123, gate: "warmrack run -- npm test", done: "Empty searches show all results."}' |
  node ~/.codex/.tmp/marketplaces/hashim-workflows/scripts/converge-pr.js
```

Codex runs shell steps directly in Node, starts fresh `codex exec` sessions for AI steps, and uses the signed-in `claude` CLI for independent reviews. The size and code reviews
run read-only. Check that standalone `codex exec` sessions can write to the worktree
and Git directory, run the gate, and push, and that Node has access to Git, the network, and `gh`. A permission granted only to the parent session does
not carry over. If a step lacks access, report the missing permission and leave the PR open. The runner prints JSON on
stdout and exits with 0 when ready, 1 on handoff or 2 on a runner error.

### Review rules

- `converge-pr`: runs the delivery loop's size check and review rounds on one open PR with fresh agents (two reviewers, a separate fixer, closure checks and arbiters). It stops at three rounds. Before round 1 a blind
  reviewer estimates the smallest correct version: at two thirds of the lines or less a fresh builder rewrites once, and
  a refused rewrite or a smaller cut goes to round 1 as a P2 finding. Size never hands back, only a much smaller home
  elsewhere does. A change of at most 50 non-test lines that the independent reviewer calls low-risk gets only that review and an
  uncounted check of its fixes: four agents when clean. On every ending after its start-up checks it writes a Review
  section into the PR body, ending in `Clean head:` with the ready head SHA or `none yet`, and returns it as `review`.
  Rounds never resume: a PR whose body shows rounds used is handed back untouched. Review bots are read once on the
  final head, with no wait. Needs `node`, `perl`, the `codex` CLI, `gh`, `jq` and the marketplace checkout (in Claude Code at
  `~/.claude/plugins/marketplaces/hashim-workflows`).
- [`scripts/codex-review.js`](scripts/codex-review.js): the one independent review a small change gets from the session
  that built it, and the review `converge-pr` runs each round. The Codex runner passes `--opus-first` automatically.
  In Codex, include it on standalone reviews and reruns too. Each host caches its results separately.
  The output names the reviewer that ran. `--pr <n>` records the result in the PR body. A first-pass correctness
  finding sends the unchanged head to `converge-pr` for verification; other small changes get `Clean head:` naming HEAD
  only when nothing counts or, on the one `--last` re-review of a fixed head, when no P0, P1 or correctness risk is
  left. Needs `node`, `perl`, `git`, the `codex` CLI and, for `--pr`, `gh`.

Independent reviews keep one idle detached worktree per repository at `<git-common-dir>/codex-review-idle`.
The next review moves it into its own directory and switches to the requested commit, so unchanged files stay
in place. Concurrent reviews get separate checkouts. If reuse fails or the checkout contains extra or modified
files, the reviewer gets a fresh checkout. To reclaim the space between reviews, run
`git worktree remove "$(git rev-parse --path-format=absolute --git-common-dir)/codex-review-idle"`.
Codex runs with `--ephemeral` and the review script keeps its logs and structured results.

On Linux, run `python3 scripts/bench_codex_review.py` to compare write volume for fresh and reused checkouts.
It uses a temporary 32 MiB repository, a stub reviewer and Git, Node and Perl. It reports Linux process I/O
counters for the first checkout and the median of three runs each for one-file and 256-file changes.
The counters include Git child processes and measure logical and accounted writes. Physical device throughput
requires a separate measurement.

## Principles

- Cut before code: at most five done lines and an optional size budget. Only the owner settles product decisions.
- A PR under review takes no new behavior; new decisions become new PRs.
- Review is capped at three rounds. A P2 fix may only change, narrow or delete code.
- Review bots are advisory. Repo rules add gates, device checks and rollout.
- Skills stay short and do not restate what the host already does well.

## Install

Codex:

```bash
codex plugin marketplace add HashimTheArab/agent-workflows
codex plugin add engineering-workflows@hashim-workflows
```

Claude Code:

```bash
claude plugin marketplace add HashimTheArab/agent-workflows
claude plugin install engineering-workflows@hashim-workflows
```

Start a new session (or run `/reload-plugins` in Claude Code) after installing.

## AGENTS.md block

The hard rules live once, between the `agents-block` markers in
[`delivery-loop/SKILL.md`](plugins/engineering-workflows/skills/delivery-loop/SKILL.md). Repos that opt in carry a
copy so every agent sees them even when the plugin is not loaded. A maintainer writes and checks the copies:

```bash
python3 scripts/agents_block.py sync path/to/AGENTS.md   # write or replace the block; appends it if absent
python3 scripts/agents_block.py check path/to/AGENTS.md  # exit 1 if missing, hand-edited or behind the source
python3 scripts/agents_block.py status [path ...]        # print the source hash and each file's state
```

Symlinked `AGENTS.md` files are followed and text outside the markers is left alone. The copy starts with a
`source: agent-workflows <sha> sha256:<hash>` line. A consumer repo can catch hand edits in CI without this repo:

```bash
sed -n '/^<!-- agents-block:start -->$/,/^<!-- agents-block:end -->$/p' AGENTS.md | sed '1,2d;$d' | shasum -a 256
```

and compare the result with the recorded hash.

A repo keeps its copy current by running [`.github/actions/agents-block-sync`](.github/actions/agents-block-sync/action.yml)
on a schedule, pinned by commit SHA. The repo must allow GitHub Actions to create pull requests.

## Review record check

[`.github/workflows/review-record.yml`](.github/workflows/review-record.yml) is a reusable workflow a repo calls on
`pull_request` (opened, synchronize, reopened, edited, ready_for_review), pinned by commit SHA, with `contents: read`
and `pull-requests: read`. It fails unless the PR body's `Clean head:` line covers the current head, plain merges of
commits already on both the default branch and the PR's target included. So a stacked PR that merges its unreviewed
parent branch turns red, and so does a PR into another long-lived branch that takes updates from that branch. The rules
are in [`scripts/review_record.py`](scripts/review_record.py).

## macOS jobs

[`macos/`](macos/README.md) holds launchd jobs for a Mac that runs many agent sessions. They are not part of the
plugin: one stops dev servers left behind by exited sessions, and one trims the Go build cache.

## Credits

Earlier versions adapted ideas from [Superpowers](https://github.com/obra/superpowers) and
[Oh My Codex](https://github.com/Yeachan-Heo/oh-my-codex). The current text is written from scratch.

## License

MIT. See [LICENSE](LICENSE).
