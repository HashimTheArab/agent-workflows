#!/bin/sh
set -eu

usage() {
  echo "Usage: $0 [--uninstall] [--opencode]" >&2
  exit 2
}

action=install
opencode=0
for arg do
  case "$arg" in
    --uninstall) action=uninstall ;;
    --opencode) opencode=1 ;;
    *) usage ;;
  esac
done
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
bin=${AGENT_WORKFLOWS_BIN:-$HOME/.local/bin}
skills=$root/plugins/engineering-workflows/skills
opencode_dir=${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills
set -- converge-pr codex-review

if [ "$opencode" = 1 ] && [ "$action" = install ]; then
  for src in "$skills"/*; do
    [ -d "$src" ] || continue
    dest=$opencode_dir/${src##*/}
    if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; then
      :
    elif [ -e "$dest" ] || [ -L "$dest" ]; then
      echo "Refusing to replace $dest" >&2
      exit 1
    fi
  done
fi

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

if [ "$opencode" = 1 ]; then
  if [ "$action" = install ]; then
    mkdir -p -- "$opencode_dir"
    for src in "$skills"/*; do
      [ -d "$src" ] || continue
      dest=$opencode_dir/${src##*/}
      if [ ! -L "$dest" ]; then ln -s "$src" "$dest"; fi
    done
    echo "Installed engineering-workflows skills in $opencode_dir. Keep this checkout on disk."
  else
    for src in "$skills"/*; do
      [ -d "$src" ] || continue
      dest=$opencode_dir/${src##*/}
      if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; then rm -- "$dest"; fi
    done
  fi
fi
