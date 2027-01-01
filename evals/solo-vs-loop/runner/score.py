"""Scores finished runs with replay.check and writes results.jsonl, which replay.py can recheck. Exits 1 if any expected run is incomplete."""
import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import check


def tokens(logs):
    """Counts sessions and tokens. Input includes cache reads. A session cut off before reporting usage counts as incomplete."""
    total = dict(codex_sessions=0, claude_sessions=0, incomplete=0, input=0, cached=0, output=0)
    threads = {}  # A resumed thread reports its running total, so only its latest usage counts.
    for log in sorted(logs.glob("codex-*.jsonl")):
        total["codex_sessions"] += 1
        events = [json.loads(line) for line in log.open() if line.startswith(('{"type":"thread.started"', '{"type":"turn.completed"'))]
        usage = [event["usage"] for event in events if event["type"] == "turn.completed"]
        if not usage:
            total["incomplete"] += 1
            continue
        threads[next(event["thread_id"] for event in events if event["type"] == "thread.started")] = usage[-1]
    for usage in threads.values():
        total["input"] += usage["input_tokens"]
        total["cached"] += usage["cached_input_tokens"]
        total["output"] += usage["output_tokens"]
    for log in logs.glob("claude-*.json"):
        total["claude_sessions"] += 1
        try:
            usage = json.loads(log.read_text())["usage"]
        except (ValueError, KeyError):
            total["incomplete"] += 1
            continue
        cached = usage.get("cache_read_input_tokens", 0)
        total["input"] += usage["input_tokens"] + cached + usage.get("cache_creation_input_tokens", 0)
        total["cached"] += cached
        total["output"] += usage["output_tokens"]
    return total


def main():
    click, out, only = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    incomplete = []

    def scored(row, tests, patch):
        try:
            return check(click, row, row["base"], tests, patch)
        except (SystemExit, subprocess.CalledProcessError) as error:
            return dict(error=str(error)[-2000:])

    archive = Path(__file__).resolve().parents[1] / "results-2026-12-15.jsonl"
    with (out / "results.jsonl").open("w") as results:
        for line in archive.read_text().splitlines():
            old = json.loads(line)
            row = {k: old[k] for k in ("case", "first", "base", "reference", "suites", "request")}
            for arm in ("solo", "loop"):
                if only and only != f"{row['case']} {arm}":
                    continue
                run = out / "runs" / f"{row['case']}-{arm}"
                if not (run / "result.json").exists():
                    incomplete.append(f"{run.name}: no result")
                    continue
                r = json.loads((run / "result.json").read_text())
                for version in ("draft", "final"):
                    if version in r:
                        r[version]["checks"] = scored(row, row["reference"], r[version]["patch"])
                        r[version]["visible"] = scored(row, row["base"], r[version]["patch"] + r[version]["tests"])
                        if "error" in r[version]["checks"] or "error" in r[version]["visible"]:
                            incomplete.append(f"{run.name}: {version} could not be scored")
                if "error" in r or "final" not in r:
                    incomplete.append(f"{run.name}: {r.get('error', 'no final version')[:300]}")
                elif arm == "loop" and r["approach_exit"] != 0:
                    incomplete.append(f"{run.name}: approach check exited {r['approach_exit']}")
                elif arm == "loop" and r["review_exit"] not in (0, 1):
                    incomplete.append(f"{run.name}: review ended with {r['review_exit']}")
                row[arm] = {k: v for k, v in r.items() if k not in ("case", "arm")} | tokens(run / "logs")
            if "solo" in row or "loop" in row:
                print(json.dumps(row, ensure_ascii=False), file=results, flush=True)
    if not (out / "results.jsonl").stat().st_size:
        incomplete.append("no runs were scored")
    if incomplete:
        sys.exit("Incomplete runs, kept in the output:\n" + "\n".join(incomplete))


if __name__ == "__main__":
    main()
