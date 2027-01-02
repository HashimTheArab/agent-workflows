# Agent Workflows

A capped delivery loop and eight specialist skills for coding agents, packaged as one plugin (`engineering-workflows`) for Claude Code, Codex, oh-my-pi (`omp`), and OpenCode. It keeps changes small, runs an independent review against the requested outcomes, and publishes only locally verified commits.

The plugin is content only: no hooks, MCP servers, daemons, or injected `AGENTS.md`/`CLAUDE.md`.

## Install

### Claude Code

```bash
claude plugin marketplace add HashimTheArab/agent-workflows
claude plugin install engineering-workflows@hashim-workflows
```

### Codex

```bash
codex plugin marketplace add HashimTheArab/agent-workflows
codex plugin add engineering-workflows@hashim-workflows
```

Start a new session (or run `/reload-plugins` in Claude Code) after installing.

### oh-my-pi (omp)

```bash
omp plugin marketplace add HashimTheArab/agent-workflows
omp plugin install engineering-workflows@hashim-workflows
```

omp reads this repository's Claude Code marketplace catalog and plugin manifest. Start a new session or run `/reload` after installing.

### OpenCode

From a checkout, link the plugin's skills into OpenCode's global skills directory:

```sh
git clone https://github.com/HashimTheArab/agent-workflows
cd agent-workflows
./install.sh --opencode
```

Keep the checkout. Run `./install.sh --opencode --uninstall` from the same checkout to remove only its links. Alternatively, point OpenCode at the skills directory in `~/.config/opencode/opencode.json`:

```json
{
  "skills": ["/absolute/path/to/agent-workflows/plugins/engineering-workflows/skills"]
}
```

Start a new session after installing.

### Standalone commands

```sh
git clone https://github.com/HashimTheArab/agent-workflows
cd agent-workflows
./install.sh
```

Keep the checkout. The installer links `converge-pr` and `codex-review` in `~/.local/bin` or `$AGENT_WORKFLOWS_BIN`.
Put that directory on `PATH`. Run `./install.sh --uninstall` from the same checkout to remove only its links.
The commands work without a marketplace install.

**Prerequisites for `converge-pr`:** `git`, `node`, `bash`, `perl`, `jq`, `gh` (with `api --slurp`), and both model CLIs (`claude` and `codex`). Run from a clean, pushed local PR branch whose `origin` points to the PR head repository.

## How `delivery-loop` works

Investigations stay solo. Code changes follow four steps:

1. **Cut:** Pick the component that already owns the data, then freeze a Problem Contract (at most five outcome-based done lines, explicit `nonGoals`, and owned files) before editing. Only the owner settles product decisions; a PR under review takes no new behavior.
2. **Build:** Implement the smallest change that meets the contract, with a regression test that fails on the old code and passes on the new.
3. **Review & Judge:** Non-risky changes of at most 150 non-test lines use `codex-review --pr` (one review plus optional `--last` fix verify). Larger or risky changes run [`converge-pr`](plugins/engineering-workflows/workflows/converge-pr.js) (up to two rounds per PR; pass `deep: true` on risky changes), with deterministic proof-first filtering, a single cross-family pre-fix judge, and mechanical size stops (`>800` gross / `>300` net draft, `>+200` gross / `>250` net review-fix growth).
4. **Verify and record:** Judge-approved P0/P1 findings get up to two locally verified fix attempts before pushing, with automatic recovery for transient reviewer or push failures; P2/P3 findings stay advisory follow-ups. The workflow reads review bots once on the final head, checks required CI, and writes the findings and `Clean head:` record into the PR body.

All hosts run [the same workflow](plugins/engineering-workflows/workflows/converge-pr.js). Claude Code runs `converge-pr` natively; Codex, omp, and OpenCode run [`scripts/converge-pr.js`](scripts/converge-pr.js) via the installed command or `node <marketplace>/scripts/converge-pr.js` (`~/.codex/.tmp/marketplaces/hashim-workflows` in Codex, `~/.omp/plugins/cache/marketplaces/hashim-workflows` in omp, or the checkout in OpenCode).

| Role | Claude Code | Codex / T3 Code |
| --- | --- | --- |
| Fixes (`execute`) | Opus (`judge`) | Opus via T3 (`execute`), Astra fallback outside T3 / on Claude usage limit |
| Extra review, judge, closure, arbitration (`reviewRisky`, `judge`) | Opus (`judge`) | Opus via T3 (`judge`), Astra fallback outside T3 / on Claude usage limit |
| Shell steps | Sonnet (`shell`) | Direct bash (Node) |
| Independent review | Sol (`reviewPrimary`) | Sol (`reviewPrimary`) |
| Independent review (usage-limit fallback) | Opus, then Astra if Opus also runs out (`reviewFallback`) | Opus, then Astra if Opus also runs out (`reviewFallback`) |

omp and OpenCode use the standalone script path (Codex CLI, with T3 Code when available).

[`models.json`](models.json) is the single source for model IDs, efforts, labels and roles. To upgrade a model, edit its entry there; the scripts and review records follow, and [`scripts/test_models.py`](scripts/test_models.py) fails if a model version appears in any other shipped file, a role uses a `banned` model, or `reviewRisky`/`judge` shares a family with `reviewPrimary`. Claude Code's native workflow cannot read files, so it passes each model's `claudeAlias` and the test checks those against the manifest. The coordinator defaults to whichever host runs the work. Opt-in profiles in `models.json` (`neon-lead` for Gemini Neon coordination; `neon-opus` for Gemini Neon coordination, Opus primary review & fixes, and Astra pre-fix judge & deep review via the Codex/T3 launcher) can be selected with `"profile": "neon-opus"`, `--profile neon-opus`, or `AGENT_WORKFLOWS_PROFILE=neon-opus` (an explicit argument overrides the env var).

In Codex, omp, and OpenCode, pass the workflow arguments as JSON on stdin from a clean, pushed PR worktree with a trusted gate command (replace the sample values for your change):

```bash
jq -n --arg wt "$PWD" \
  '{wt: $wt, base: "main", pr: 123, gate: "npm test", done: "Empty searches show all results."}' |
  converge-pr
```

When the extra review should use Opus if available, run the Codex launcher with `"opusFirst": true`. It adds an independent `reviewRisky` (Opus) review and automatically uses Astra if Claude reports an exhausted usage limit. The review record names the model that answered. Use the Codex launcher from the start for this fallback, since Claude Code's native workflow can pause outside the script when its usage runs out.

To restrict a run to specific `models.json` keys or IDs, pass `"models": ["opus"]` (or `"sol,opus"`) or export `AGENT_WORKFLOWS_ALLOWED_MODELS=opus`. When both are set, their intersection applies so a workflow call can narrow a session lock but never widen it. Allowlists always take precedence over any active `profile`: roles reroute within the allowlist, refuse every other model (in T3 Code, on standalone CLIs, and on reported `executedModel`), and never fall back outside it; when locked to one model, `deep: true` runs a second fresh context on that model. Non-Codex models in the Codex launcher require T3 Code; native Claude Code requires Opus (use the Codex/T3 launcher for `neon-opus` unless locked to Opus, or for non-Opus locks) and cannot read env before its first step, so pass `models` and `profile` there.

See [`delivery-loop/SKILL.md`](plugins/engineering-workflows/skills/delivery-loop/SKILL.md#3-review--judge-single-discovery--delta-verify) for arguments, review selection, finding dispositions, and publication rules.

## Skills

Skills stay short and avoid restating what the host already does well.

| Skill | What it does | Evals |
| --- | --- | --- |
| [`delivery-loop`](plugins/engineering-workflows/skills/delivery-loop/SKILL.md) | Cut, build, independently review, and verify a code PR against requested outcomes. | [Solo vs loop (6 Click tasks, 0.18.0)](evals/solo-vs-loop/README.md), [18 merged PRs](evals/delivery-loop/README.md) (earlier multi-round workflow) |
| [`blast-radius`](plugins/engineering-workflows/skills/blast-radius/SKILL.md) | Map the one safety fact and apply the 5-rung proof ladder before risky edits or reviews. | — |
| [`advisory-panel`](plugins/engineering-workflows/skills/advisory-panel/SKILL.md) | Consult a read-only 3-model advisory panel before architecture, design, sequencing, or non-obvious coding decisions, with evidence-based coordinator synthesis and blind PR review handoff. | — |
| [`simplify-diff`](plugins/engineering-workflows/skills/simplify-diff/SKILL.md) | Find the smallest correct version of an overgrown diff on request. | [12 paired Claude Code edits](evals/simplify-diff/README.md) |
| [`best-practice-research`](plugins/engineering-workflows/skills/best-practice-research/SKILL.md) | Answer version-sensitive questions from primary sources, or run a multi-model panel on industry practice and settle on one recommendation. | — |
| [`review-against-standards`](plugins/engineering-workflows/skills/review-against-standards/SKILL.md) | Judge a concrete design, flow, copy, campaign, product rule or architecture proposal against agreed standards with blind cross-family judges. | — |
| [`visual-ui-scoring-loop`](plugins/engineering-workflows/skills/visual-ui-scoring-loop/SKILL.md) | Capture a rendered UI, gate it in a real browser, and polish it until three blind cross-family judges each score it 90/100 or higher with no blockers. | [Live gate fixtures](evals/visual-ui-scoring-loop/live.mjs) |
| [`funnel-turnaround`](plugins/engineering-workflows/skills/funnel-turnaround/SKILL.md) | Sequence live capture, blind cold read, primary-source research, standards review, visual scoring and a validation contract for broken acquisition-to-activation funnels under an 18-turn cap. | — |
| [`design-product-identity`](plugins/engineering-workflows/skills/design-product-identity/SKILL.md) | Design and ship a product logo or app-icon family as deterministic vector geometry. | — |
| [`service-dashboard-design`](plugins/engineering-workflows/skills/service-dashboard-design/SKILL.md) | Lay out and check an operational dashboard for a live service, with sourced query and threshold rules. | — |
| [`macos-resource-triage`](plugins/engineering-workflows/skills/macos-resource-triage/SKILL.md) | Diagnose what is making a Mac hot, slow, or memory-constrained before stopping anything. | — |

## Repo integrations (optional)

### `AGENTS.md` block

The hard delivery rules live once between `<!-- agents-block:start -->` and `<!-- agents-block:end -->` in [`delivery-loop/SKILL.md`](plugins/engineering-workflows/skills/delivery-loop/SKILL.md). Repos that opt in carry a copy so every agent sees them even when the plugin is not loaded.

Sync or check copies with [`scripts/agents_block.py`](scripts/agents_block.py):

```bash
python3 scripts/agents_block.py sync path/to/AGENTS.md   # write or replace the block; appends if absent
python3 scripts/agents_block.py check path/to/AGENTS.md  # exit 1 if missing, hand-edited, or behind source
python3 scripts/agents_block.py status [path ...]        # print the source hash and each file's state
```

Symlinked `AGENTS.md` files are followed and text outside the markers is untouched. Each synced copy begins with `<!-- source: agent-workflows <sha> sha256:<hash> -->`, so a consumer repo can catch hand edits in CI without cloning this repo:

```bash
sed -n '/^<!-- agents-block:start -->$/,/^<!-- agents-block:end -->$/p' AGENTS.md | sed '1,2d;$d' | shasum -a 256
```

Compare the output against the recorded hash. To keep a repo's copy current automatically, run [`.github/actions/agents-block-sync`](.github/actions/agents-block-sync/action.yml) on a schedule, pinned by commit SHA. The repo must allow GitHub Actions to create pull requests.
The action fetches the rules file at a fixed commit, checks the exact update after validation, and skips a second open sync PR for the same base.
It squash-merges the verified head by default. An existing PR leaves automatic sync incomplete and fails the run.
Set `merge: "false"` for manual review. Use a shared workflow concurrency group per target branch.

### `Review record` CI check

[`.github/workflows/review-record.yml`](.github/workflows/review-record.yml) is a reusable workflow a repo calls on `pull_request` (`opened`, `synchronize`, `reopened`, `edited`, `ready_for_review`), pinned by commit SHA, with `contents: read` and `pull-requests: read`.

> **Upgrading to 0.11:** Update the checker pin before upgrading. New approvals use `Clean head: <head> from <merge-base>`, which older checkers reject. The updated checker accepts legacy records and rejects changed or ambiguous merge bases on new records.

The check fails unless the PR body's `Clean head:` line covers the current head, plain merges of commits already on both the default branch and the PR's target included. A stacked PR that merges its unreviewed parent branch turns red, and so does a PR targeting another long-lived branch that pulls in updates from that branch. See [`scripts/review_record.py`](scripts/review_record.py) for the exact rules.

### macOS maintenance jobs

[`macos/`](macos/README.md) holds per-user `launchd` jobs and shell wrappers for Macs running many agent sessions (not part of the plugin): `orphan-reaper` stops dev servers and emulators left behind by exited sessions, `go-cache-trim` prunes unused Go build-cache entries, and `build-queue` serializes concurrent non-interactive builds behind one per-user lock.

Gates run in Bash with `-e` and `pipefail`. Each run keeps a private log in the worktree’s Git directory.
On a failed gate or exhausted GitHub read, the local result includes `failure.exitCode`, `failure.logPath` and a short `failure.diagnostic`.
Keep these logs private and remove them when no longer needed.

## Internals and advanced usage

<details>
<summary>Codex runner permissions, sandboxes, and exit codes</summary>

- Codex runs shell steps directly in Node and starts fresh `codex exec` sessions for AI steps with explicit sandbox modes: `read-only` for review and arbitration, `danger-full-access` for fixes and closure (so `git commit` and throwaway worktrees can write to `.git`), with one retry on untouched rate limits.
- Independent reviews run through [`scripts/codex-review.js`](scripts/codex-review.js) (`reviewPrimary` first, then `reviewFallback` on usage limits).
- Inside T3 Code (`T3_ACP_MCP_NODE` or `T3_ACP_MCP_CALL`), [`scripts/t3-delegate.js`](scripts/t3-delegate.js) queries `orchestrator_capabilities` and routes `codex-review.js` and `converge-pr.js` model steps through T3 Code's enabled providers (such as `codexProxy` and `claudeProxy`) via `delegate_task`, falling back to the standalone CLIs outside T3 Code or when `AGENT_WORKFLOWS_NO_T3=1`.
- Verify that standalone `codex exec` sessions can write to the worktree and `.git`, and that Node has access to the gate command, `git push`, network, and `gh`. Permissions granted only to the parent session do not carry over. If a step lacks access, report the missing permission and leave the PR open.
- [`scripts/converge-pr.js`](scripts/converge-pr.js) prints JSON on stdout and exits `0` when ready, `1` on handoff, or `2` on a runner error.

</details>

<details>
<summary>Resuming after interruptions (<code>Resume:</code> checkpoints)</summary>

- A `Resume:` marker in the PR body identifies a private checkpoint in the worktree's Git directory.
- Restore access and rerun with the same arguments and checkout once GitHub shows the pushed head.
- Changed inputs, a new merge base, or unexpected head changes require reconciliation. Without a matching checkpoint, spent rounds stay spent.

</details>

<details>
<summary>Standalone detached reviewer (<code>scripts/codex-review.js</code>)</summary>

- [`scripts/codex-review.js`](scripts/codex-review.js) accepts `--done "..."` and requires it with `--pr <n>`.
- After a PR already has a `Clean head: <sha> from <base>` and a small CI, lint or bot fix or a merge of the default branch into a PR that targets it moves `HEAD`, run `node scripts/codex-review.js <base> --since <clean head> --pr <n> --done "<outcomes>"`. For a base merge it reviews and counts only what the conflict resolution changed from Git's automatic merge; a plain merge needs no review. Clean deltas (`<=200` cumulative non-test lines from the original clean head, no P0/P1 blockers) advance `Clean head:` in place without spending the 2-blocker repair budget, including terminal verification of a fix after two blocker follow-ups. Unchanged trees after a blocker, larger cumulative deltas, rebases, merges into stacked PRs or of anything not on the base, retargets or a 3rd blocker-bearing follow-up leave `Clean head:` unadvanced.
- For a design or approach check, start with `node scripts/codex-review.js <base> --approach --done "<brief>"` on a clean checkout when the host permits standalone reviewers. Include a proposed design in the brief or commit the change locally. The `reviewRisky` model (Opus) runs first. Only a structured Opus error reporting a usage limit sends the same brief to Astra. Each reviewer has five minutes by default, configurable with `--approach-timeout <seconds>`. A timeout, generic HTTP 429, log output or an unknown error leaves the check incomplete. Name the returned `reviewer` and summarize the `approach` outside the PR's review section. Keep any example review markers quoted. The independent review is still required.
- Every host runs `reviewPrimary` (Sol) first; `--opus-first` remains available for explicit Opus-first CLI runs (with Astra fallback on usage limit), and `--profile <name>` (or `AGENT_WORKFLOWS_PROFILE`) applies a `models.json` profile such as `neon-opus`. `--models <list>` (and `AGENT_WORKFLOWS_ALLOWED_MODELS`) restricts and reroutes reviews to the listed models with no fallback outside them, alone or with `--approach` or `--profile`.
- Exit `75` means the detached worker is still active. Repeat the same command to collect its output. The cache includes the outcomes.
- Use `converge-pr` for delivery, including small PRs.

</details>

<details>
<summary>Idle worktree reuse and Linux I/O benchmark</summary>

- Independent reviews keep one idle detached worktree per repository at `<git-common-dir>/codex-review-idle`. The next review moves it into its own directory and switches to the requested commit, leaving unchanged files in place. Concurrent reviews get separate checkouts; if reuse fails or the checkout contains extra or modified files, the reviewer gets a fresh checkout.
- Codex runs with `--ephemeral`; the review script keeps its logs and structured results under `<git-common-dir>/codex-review/`, `opus-review/` or `approach-review/` (suffixed with a short hash of the allowlist when `--models` or `AGENT_WORKFLOWS_ALLOWED_MODELS` is set).
- Reclaim the space between reviews with:

  ```bash
  git worktree remove "$(git rev-parse --path-format=absolute --git-common-dir)/codex-review-idle"
  ```

- On Linux, [`scripts/bench_codex_review.py`](scripts/bench_codex_review.py) compares write volume for fresh and reused checkouts using a temporary 32 MiB repository (1,024 files), a stub reviewer, Git, Node, and Perl:

  ```bash
  python3 scripts/bench_codex_review.py
  ```

  It reports Linux `/proc/self/io` logical (`wchar`) and accounted (`write_bytes`) write counters (including Git child processes) for the first checkout and the median of three runs each for 1-file and 256-file changes. Physical device throughput requires a separate measurement.

</details>

## Credits

Earlier versions adapted ideas from [Superpowers](https://github.com/obra/superpowers) and [Oh My Codex](https://github.com/Yeachan-Heo/oh-my-codex). The current text is written from scratch.

## License

MIT. See [LICENSE](LICENSE).
