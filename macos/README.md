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
