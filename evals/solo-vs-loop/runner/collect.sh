#!/bin/bash
# collect.sh <click clone> <empty output dir>: runs all six tasks in both arms, then writes <output dir>/results.jsonl.
# MODEL_PROXY=host:port is where agents reach their models; host must be a name, not an IP or localhost. EVAL_HOME holds config.toml (Codex) and settings.json (Claude Code).
# ONLY="case arm" runs a single one. Exits 1 if any expected run is incomplete.
# Agents get no route to the internet, but can reach each other and may reach this host. Their containers run without seccomp or
# AppArmor so Codex can nest its own sandbox. Use a disposable host.
set -euo pipefail
: "${MODEL_PROXY:?host:port}" "${EVAL_HOME:?directory with config.toml and settings.json}"
here=$(cd "$(dirname "$0")" && pwd); repo=$(cd "$here/../../.." && pwd); click=$(cd "$1" && pwd); mkdir -p "$2"; out=$(cd "$2" && pwd)
[ -z "$(ls -A "$out")" ] || { echo "$out is not empty" >&2; exit 1; }
tasks=$repo/evals/solo-vs-loop/results-2026-12-15.jsonl; image=solo-vs-loop net=solo-vs-loop-$$ proxy=solo-vs-loop-proxy-$$
if [ -n "${ONLY:-}" ]; then
  read -r case arm extra <<<"$ONLY"
  { [ -z "$extra" ] && [[ $arm = solo || $arm = loop ]] && jq -e -s --arg c "$case" 'any(.[]; .case == $c)' "$tasks" >/dev/null; } ||
    { echo "ONLY must be a case and solo or loop, such as \"context loop\"; cases: $(jq -r .case "$tasks" | xargs)" >&2; exit 2; }
  ONLY="$case $arm"
fi
mkdir -p "$out"/{kit/repo,runs,logs}
cp -r "$here/bin" "$here/driver.py" "$out/kit/"; cp -r "$repo/scripts" "$repo/plugins" "$repo/models.json" "$out/kit/repo/" # no evals: they hold answers
cleanup() { docker ps -aq --filter "network=$net" | xargs -r docker rm -f; docker network rm "$net"; rm -rf "$out"/runs/*/home; } >/dev/null 2>&1
trap cleanup EXIT; trap 'exit 130' INT TERM
docker build -q -t $image "$here" >/dev/null
docker network create --internal "$net" >/dev/null
docker run -d --name "$proxy" -e TO="$(getent ahostsv4 "${MODEL_PROXY%:*}" | awk 'NR == 1 { print $1 }')" -e PORT="${MODEL_PROXY##*:}" $image node -e '
const net = require("net"), { TO, PORT } = process.env
net.createServer((c) => { const u = net.connect(PORT, TO), end = () => { c.destroy(); u.destroy() }
  c.pipe(u).pipe(c); c.on("error", end); u.on("error", end) }).listen(PORT)' >/dev/null
docker network connect --alias "${MODEL_PROXY%:*}" "$net" "$proxy"

one() {
  local case=$1 arm=$2 d=$out/runs/$1-$2 task; task=$(jq -c --arg c "$case" 'select(.case == $c)' "$tasks")
  mkdir -p "$d"/{wt,logs,home/.codex,home/.claude}; chmod 700 "$d/home"
  jq '{case, suites, request}' <<<"$task" > "$d/task.json"
  git -C "$click" archive "$(jq -r .base <<<"$task")" | tar -x -C "$d/wt"
  cp "$EVAL_HOME/config.toml" "$d/home/.codex/"; cp "$EVAL_HOME/settings.json" "$d/home/.claude/"
  export GIT_CONFIG_GLOBAL=/dev/null; git init -q --bare -b main "$d/remote.git"; cd "$d/wt"; git init -q -b main
  git config user.name eval; git config user.email eval@example.invalid; git add -A; git commit -qm "Click base"
  git push -q "$d/remote.git" main main:work; git checkout -qb work
  git remote add origin git@github.com:o/r.git; git config core.sshCommand /kit/bin/ssh; git config ssh.variant ssh
  git config url./work/remote.git.insteadOf https://github.com/o/r
  git update-ref refs/remotes/origin/main main; git update-ref refs/remotes/origin/work main; git branch -q --set-upstream-to=origin/work work
  docker run --rm --init --network "$net" --cpus 3 --memory 6g --pids-limit 1024 --user "$(id -u):$(id -g)" \
    --security-opt seccomp=unconfined --security-opt apparmor=unconfined -v "$d:/work" -v "$out/kit:/kit:ro" -w /work/wt \
    -e HOME=/work/home -e PATH=/kit/bin:/opt/venv/bin:/usr/local/bin:/usr/bin:/bin -e PYTHONPATH=src -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
    -e PYTHONDONTWRITEBYTECODE=1 -e T3_ACP_MCP_CALL=/kit/bin/t3-call -e DISABLE_AUTOUPDATER=1 -e CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    $image python /kit/driver.py "$arm" > "$d/logs/driver.log" 2>&1
  echo "$case $arm done"
}
queue() { jq -r '.first as $f | .case + " " + $f, .case + " " + (["solo", "loop"] - [$f])[0]' "$tasks"; }
while read -r case arm; do
  while [ "$(jobs -rp | wc -l)" -ge 3 ]; do sleep 2; done
  (trap '[ $? = 0 ] || echo "$case $arm failed: see runs/$case-$arm/logs" >&2' EXIT; one "$case" "$arm") </dev/null &
done < <(if [ -n "${ONLY:-}" ]; then echo "$ONLY"; else queue; fi)
wait
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e 'GIT_CONFIG_VALUE_0=*' \
  -v "$repo/evals/solo-vs-loop:/eval:ro" -v "$click:/click:ro" -v "$out:/out" $image python /eval/runner/score.py /click /out "${ONLY:-}"
