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
