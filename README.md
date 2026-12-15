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

## Workflows (Claude Code)

- `converge-pr`: runs the delivery loop's size check and review rounds on one open PR with fresh agents (Codex Sol
  and Opus reviewers, a separate fixer, closure checks and arbiters). It stops at three rounds. Before round 1 a blind
  reviewer estimates the smallest correct version: at two thirds of the lines or less a fresh builder rewrites once, and
  a refused rewrite or a smaller cut goes to round 1 as a P2 finding. Size never hands back, only a much smaller home
  elsewhere does. A change of at most 50 non-test lines that Codex calls low-risk gets only the Codex review and an
  uncounted check of its fixes: four agents when clean. On every ending after its start-up checks it writes a Review
  section into the PR body, ending in `Clean head:` with the ready head SHA or `none yet`, and returns it as `review`.
  Rounds never resume: a PR whose body shows rounds used is handed back untouched. Review bots are read once on the
  final head, with no wait. Needs `node`, `perl`, the `codex` CLI, `gh`, `jq` and the marketplace checkout at
  `~/.claude/plugins/marketplaces/hashim-workflows`.

  Sonnet handles a single located P2 on a low-risk, one-file change and checks a focused fix with a named test. Opus
  handles broader fixes, Sonnet handoffs on the same head, and arbitration.
- [`scripts/codex-review.js`](scripts/codex-review.js): the one Codex review a small change gets from the session
  that built it, and the review `converge-pr` runs each round. When Codex is over its usage limit, and only then,
  Claude Opus 5.5 runs the same review, read-only; the output names the reviewer that ran. `--pr <n>` writes the
  result into the PR body, with `Clean head:` naming HEAD only for a small, low-risk change with nothing counted, or,
  on the one `--last` re-review of a fixed head, with no P0 or P1 left. Needs `node`, `perl`, `git`, the `codex` CLI and, for `--pr`, `gh`.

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
