#!/bin/sh
set -eu

case "$*" in
  "") action=install ;;
  --uninstall) action=uninstall ;;
  *) echo "Usage: $0 [--uninstall]" >&2; exit 2 ;;
esac
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
bin=${AGENT_WORKFLOWS_BIN:-$HOME/.local/bin}
set -- converge-pr codex-review

for cmd do
  dest=$bin/$cmd
  src=$root/scripts/$cmd.js
  if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; then
    if [ "$action" = uninstall ]; then rm -- "$dest"; fi
  elif [ "$action" = install ] && { [ -e "$dest" ] || [ -L "$dest" ]; }; then
    echo "Refusing to replace $dest" >&2
    exit 1
  fi
done

if [ "$action" = install ]; then
  mkdir -p -- "$bin"
  for cmd do
    if [ ! -L "$bin/$cmd" ]; then ln -s "$root/scripts/$cmd.js" "$bin/$cmd"; fi
  done
  echo "Installed converge-pr and codex-review in $bin. Keep this checkout on disk."
fi
