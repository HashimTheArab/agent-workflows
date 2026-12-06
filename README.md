# Agent Workflows

A short delivery loop for coding agents, plus a few specialist skills, packaged as one plugin for Claude Code and
Codex. The plugin is content only: no hooks, MCP servers, daemons or injected `AGENTS.md`/`CLAUDE.md`.

## Skills

- `delivery-loop`: cut a change to done lines and an optional size budget, build the smallest version, run a blind size
  check, then at most three review rounds. Loads on ordinary coding tasks.
- `simplify-diff`: find the smallest correct version of an overgrown diff; the method behind the size check.
- `best-practice-research`: answer version-sensitive or external-standard questions from primary sources.
- `design-product-identity`: design and ship a product logo or app-icon family.
- `service-dashboard-design`: lay out and check an operational dashboard for a live service, with sourced rules.
- `macos-resource-triage`: find what is making a Mac hot or slow.

## Workflows (Claude Code)

- `converge-pr`: runs the delivery loop's size check and review rounds on one open PR with fresh agents (a Codex Sol
  review script and an Opus reviewer, a separate fixer, closure checks and arbiters). It stops at three rounds. Each
  shell step is one agent: the base fetch also counts the lines and reads the rounds used, and round 1's Codex step
  also runs the gate. Non-test lines leave out tests, fixtures, snapshots, lockfiles and generated files by a fixed
  path pattern, and count added, deleted and moved lines apart. A change of more than 50 lines starts the blind size
  check beside both round-1 reviews; at two thirds of the lines or less a fresh builder rewrites once and both reviews
  rerun, and a refused rewrite or a smaller cut goes to round 1 as a P2 finding. An estimate that is not smaller, or a
  diff with no non-test lines, gives no size finding. Size never hands back, only a much smaller home elsewhere does.
  A change of at most 50 lines that Codex calls low-risk gets only the Codex review and an uncounted check of its
  fixes: four agents when clean. On every ending after its start-up checks it writes a Review section into the PR body
  (size check, each round's findings, what it fixed, what remains, what it did not count, bots, rounds used, and
  `Clean head:` with the ready head SHA or `none yet`) and returns it as `review`; if that write fails it hands back,
  and the caller saves `review` in the body. Rounds never resume: a run reads the rounds used from the PR body and
  hands back a PR that already used any, or a failed start-up (fetch, `jq`), with the body untouched. Review bots are
  read once on the final head with no wait: it fixes, rejects or lists each open bot thread, hands back a P0/P1 one,
  and lists the bots with no result on that head. With `replyBots` it also replies and resolves threads. Needs `node`,
  the `codex` CLI, `gh`, `jq` and the marketplace checkout at `~/.claude/plugins/marketplaces/hashim-workflows`.
- [`scripts/codex-review.js`](scripts/codex-review.js): the one Codex review a small change gets from the session
  that built it, and the review `converge-pr` runs each round. It reviews the pushed, clean HEAD in a detached copy and
  prints the findings as JSON; exit 75 means it is still running, so run it again. When Codex is over its usage or
  rate limit, and only then, a fresh Claude Opus 5.5 at high effort runs the same review; the output and the PR body
  name the reviewer that ran. `--pr <n>` writes the result into
  the PR body, with `Clean head:` naming HEAD only when nothing counts.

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
