"""Scores finished runs with replay.check and writes results.jsonl, which replay.py can recheck."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import check


def tokens(logs):
    """Counts sessions and tokens. Input includes cache reads. A session cut off before reporting usage counts as incomplete."""
    total = dict(codex_sessions=0, claude_sessions=0, incomplete=0, input=0, cached=0, output=0)
    for log in logs.glob("codex-*.jsonl"):
        total["codex_sessions"] += 1
        usage = [json.loads(line)["usage"] for line in log.open() if line.startswith('{"type":"turn.completed"')]
        if not usage:
            total["incomplete"] += 1
            continue
        total["input"] += usage[-1]["input_tokens"]
        total["cached"] += usage[-1]["cached_input_tokens"]
        total["output"] += usage[-1]["output_tokens"]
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
    click, out = sys.argv[1], Path(sys.argv[2])
    archive = Path(__file__).resolve().parents[1] / "results-2026-12-15.jsonl"
    with (out / "results.jsonl").open("w") as results:
        for line in archive.read_text().splitlines():
            old = json.loads(line)
            row = {k: old[k] for k in ("case", "first", "base", "reference", "suites", "request")}
            for arm in ("solo", "loop"):
                run = out / "runs" / f"{row['case']}-{arm}"
                if not (run / "result.json").exists():
                    continue
                r = json.loads((run / "result.json").read_text())
                for version in ("draft", "final"):
                    if version in r:
                        r[version]["checks"] = check(click, row, row["base"], row["reference"], r[version]["patch"])
                        r[version]["visible"] = check(click, row, row["base"], row["base"], r[version]["patch"] + r[version]["tests"])
                row[arm] = {k: v for k, v in r.items() if k not in ("case", "arm")} | tokens(run / "logs")
            if "solo" in row or "loop" in row:
                print(json.dumps(row, ensure_ascii=False), file=results, flush=True)


if __name__ == "__main__":
    main()
