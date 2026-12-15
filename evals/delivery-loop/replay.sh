#!/usr/bin/env bash
# Run one archived PR in a disposable Linux environment with no credentials.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# != 2 ]]; then
    echo "Usage: bash replay.sh REPO PR" >&2
    exit 2
fi
row=$(awk -F '[/\t]' -v repo="$1" -v pr="$2" '
    NR>1 && $5==repo && $7==pr {print $5, $7, $8, $9}' cases.tsv)
[[ -n $row ]] || { echo "Unknown case" >&2; exit 2; }
read -r repo pr first final <<<"$row"
case "$repo/$pr" in
    agent-workflows/44) check=(python3 scripts/validate.py) ;;
    agent-workflows/58) check=(python3 evals/simplify-diff/run.py evals/simplify-diff/results.jsonl) ;;
    agent-workflows/43) check=(python3 -m unittest discover -s scripts -p test_codex_review.py) ;;
    agent-workflows/*) check=(python3 -m unittest discover -s scripts -p test_converge_pr.py) ;;
    gophertunnel/313) check=(go test -count=1 ./minecraft/p2p) ;;
    gophertunnel/333) check=(go test -count=1 ./minecraft/nbt) ;;
    gophertunnel/*) check=(go test -count=1 ./minecraft/resource) ;;
    go-nethernet/26) check=(go test -count=1 . -run '^Test(Cork|Send|ConcurrentSend)') ;;
    go-nethernet/27) check=(go test -count=1 ./discovery -run '^Test(Reliable|SignalSends|SignalRepeats|Acknowledgement|FullReceived|InvalidReliable)') ;;
    go-nethernet/*) check=(go test -count=1 . -run '^Test(HostInterfaces|GatherOnManyAdapters|HostNetReads|STUNResult|ListenerAnswersWithoutMAC)') ;;
esac

# The Python suites can silently skip every case when a tool is missing.
if [[ ${check[1]} == -m ]]; then
    for tool in node jq perl; do
        command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 2; }
    done
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
git init --bare -q history
git -C history fetch -q --no-tags --depth=80 "https://github.com/HashimTheArab/$repo.git" "$final"
git -C history merge-base --is-ancestor "$first" "$final"
git -C history diff --name-only "$first" "$final" -- '*_test.go' 'scripts/test_*.py' > tests

measure() {
    local name=$1 code=$2 suite=$3 status=0
    mkdir "$name"
    git -C history archive "$code" | tar -x -C "$name"
    if [[ $suite != "$code" ]]; then
        while read -r path; do
            git -C history show "$suite:$path" > "$name/$path"
        done < tests
    fi
    (cd "$name" && "${check[@]}") || status=$?
    printf '%s/%s %s exit=%s\n' "$repo" "$pr" "$name" "$status"
}

measure first "$first" "$first"
measure final "$final" "$final"
if [[ -s tests ]]; then
    measure first-with-final-tests "$first" "$final"
    measure final-with-first-tests "$final" "$first"
fi
