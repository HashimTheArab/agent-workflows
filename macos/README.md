# macOS maintenance jobs

Per-user launchd jobs for a Mac that runs many agent sessions. Not part of the plugin.

- `orphan-reaper`: every 30 min, stops dev servers and emulators whose launching session has exited and that are
  older than 12h. It skips anything a live `claude` or `codex` session is working in or above, and anything started
  as `keep-alive <command>`. Run `orphan-reaper --dry-run` to see what it would stop. It logs to
  `~/Library/Logs/orphan-reaper.log`.
- `go-cache-trim`: every hour, deletes Go build-cache entries unused for 6h. It logs to
  `~/Library/Logs/go-cache-trim.log`.

Install (the reaper scripts go in `~/.local/bin`):

```bash
install -m 755 macos/orphan-reaper/orphan-reaper macos/orphan-reaper/keep-alive ~/.local/bin/
cp macos/*/*.plist ~/Library/LaunchAgents/
for p in macos/*/*.plist; do launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/"$(basename "$p")"; done
```

## Build queue

Run `macos/build-queue/install` on each Mac. It adds a startup line to
`~/.zshenv`, `~/.zlogin`, `~/.bash_profile` and `~/.bashrc`. New non-interactive
shells that load these files queue common Go, Make, Xcode, Gradle and JS builds
and tests behind one per-user lock. Interactive shells, Gradle run tasks and continuous
builds stay outside the queue. Make skips common server goals. It checks literal
defaults without evaluating the Makefile and queues unknown defaults.

A new `.bash_profile` loads the first readable
`.bash_login` or `.profile`. Rerun after installing a new tool.

Absolute paths, existing shells and custom scripts can bypass the queue.
For an uncovered command, use `lockf -k "$HOME/.local/state/agent-build.lock" command`.
Leave watch sessions and servers outside the lock. To disable, remove the four
startup lines sourcing `~/.local/share/agent-build/activate` and start a new shell.

Run `python3 macos/build-queue/test_queue.py` on macOS to check locking with stand-in tools.

## Scratch cleanup

Use on a trusted, single-user development account with Python 3.11+.
Start with a dry run. Supply the scratch root followed by any directories
whose immediate children are linked Git worktrees. For installation, use
absolute paths without symlinks. Keep scratch under your home directory.
Worktree parents can be on external volumes.

```bash
roots=("$HOME/dev/scratch" "$HOME/dev/work/project/worktrees")
python3 macos/scratch-cleanup/cleanup.py "${roots[@]}"
plist=$(python3 macos/scratch-cleanup/cleanup.py --install "${roots[@]}") &&
  launchctl bootstrap "gui/$(id -u)" "$plist"
```

The LaunchAgent runs at login and when entries change in a watched directory.
It checks temporary folders named like `test.Abc123` after three idle days
and linked worktrees after seven. The scratch pass skips tasks that overlap
a selected worktree parent. It only removes installed `node_modules`
and Next.js build output at a lockfile-backed project root or under `apps/*`.
It skips checkouts with assume-unchanged entries or present skip-worktree
files, including in initialized submodules.
Keep source and evidence outside these generated directories. Put `.keep`
in a task root to opt out.

The cleaner watches each candidate with macOS FSEvents during validation.
It skips removal if the event stream cannot confirm delivery. Removal
rechecks `.keep` and each entry's identity and modification time. A change
can stop cleanup partway through a generated directory.

Worktrees and scratch roots survive cleanup. File ages, Git status, open
files and script paths in process arguments and `NODE_OPTIONS` are
snapshots. Relative paths use the process's current working directory.
A write after a file was checked can be missed. Pin an
idle workspace before resuming work or leaving a job between commands. Run with
`--apply` for a manual sweep. To disable or update, run
`launchctl bootout "gui/$(id -u)/local.agent-scratch-cleanup"` and remove
`~/Library/LaunchAgents/local.agent-scratch-cleanup.plist`.
