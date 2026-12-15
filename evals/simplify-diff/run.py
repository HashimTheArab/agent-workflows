"""Collect paired Claude Code edits or replay archived programs on Linux."""

import argparse
import csv
import io
import json
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1] / "plugins/engineering-workflows/skills/simplify-diff/SKILL.md"
MODEL = "claude-sonnet-5-5"
PROMPT = """Simplify the proposed app.py before we merge it. Keep the CLI's behavior,
validation and compatibility. Make future maintenance easier. Read domain.py, which
ships separately and cannot be changed. Edit only app.py, using the Python standard
library. The only public entry point is python3 app.py. I'll run the checks externally.
When you've finished editing, reply briefly."""
TASKS = ("export", "settings", "receipt", "replay")
TRIALS = range(1, 4)
ARMS = ("plain", "skill")


def collect(task, trial, arm):
    prompt = PROMPT
    if arm == "skill":
        prompt += "\n\nApply this skill:\n" + SKILL.read_text()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name in ("app.py", "domain.py"):
            (work / name).write_bytes((HERE / task / name).read_bytes())
        start = time.monotonic()
        run = subprocess.run([
            "claude", "-p", "--safe-mode", "--restricted", "--strict-mcp-config",
            "--no-session-persistence", "--tools", "Read,Write,Edit",
            "--permission-mode", "acceptEdits", "--model", MODEL, "--effort", "medium",
            "--output-format", "json", "--", prompt,
        ], cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=True)
        seconds = round(time.monotonic() - start, 2)
        result = json.loads(run.stdout)
        if result["is_error"] or set(result["modelUsage"]) != {MODEL} or result["permission_denials"]:
            raise RuntimeError(f"Invalid session: {task} {trial} {arm}")
        if (work / "domain.py").read_bytes() != (HERE / task / "domain.py").read_bytes():
            raise RuntimeError("Agent changed the external contract")
        usage = result["usage"]
        return dict(task=task, trial=trial, arm=arm, seconds=seconds, model=MODEL,
                    turns=result["num_turns"], output_tokens=usage["output_tokens"],
                    input_tokens=usage["input_tokens"], cache_read=usage["cache_read_input_tokens"],
                    cache_write=usage["cache_creation_input_tokens"], source=(work / "app.py").read_text())


def collect_all(path):
    with path.open("x") as out, ThreadPoolExecutor(max_workers=2) as pool:
        # The fourth task was added after the first three tied.
        for tasks in (TASKS[:3], TASKS[3:]):
            for trial in TRIALS:
                for i, task in enumerate(tasks):
                    arms = ARMS if (trial + i) % 2 else ARMS[::-1]
                    pair = [pool.submit(collect, task, trial, arm) for arm in arms]
                    for future in pair:
                        row = future.result()
                        print(json.dumps(row), file=out, flush=True)
                        print(task, trial, row["arm"], row["seconds"], flush=True)


def cases(task):
    if task == "export":
        header = ["Order", "Customer", "Total", "Notes"]
        order = dict(ref="A", buyer="Li, B", cost=20, total=0, note='a\n"b"')
        cells = ["A", "Li, B", "0", order["note"]]
        yield "", [], [header]
        yield "", [order, {"ref": "B"}], [header, cells, ["B", "", "", ""]]
        yield 'COLUMNS.update(region="Region", margin=None)', [dict(order, region="UK", margin=9)], [
            header + ["Region"], cells + ["UK"]]
    elif task == "settings":
        default = dict(workers=4, delay=0, attempts=3)
        limits = dict(workers=64, delay=300, attempts=1)
        yield "", [{}, limits], [default, limits]
        invalid = [None, [], {"workers": True}, {"delay": -1}, {"delay": 0.5},
                   {"attempts": 11}, {"other": 1}, {"workers": None}]
        yield "", invalid, [None] * len(invalid)
        yield 'OPTIONS["batch"] = (8, 1, 20)', [{}, {"batch": 1}, {"batch": 21}], [
            dict(default, batch=8), dict(default, batch=1), None]
    elif task == "replay":
        old = dict(destination="A", quantity=2)
        saved = dict(old, agreed_price=50, expedited=True, memo="dock")
        edits = [dict(id=1, changes={"quantity": 0}), dict(id=1, changes={"quantity": 3}),
                 dict(id=1, changes={"memo": "duplicate"}), dict(id=2, changes={"expedited": False}),
                 dict(id=3, changes={"quantity": 9, "agreed_price": 0})]
        notices = [dict(to="A", units=3, rush=True), dict(to="A", units=3, rush=False)]
        yield "", dict(saved=old, edits=[]), dict(
            saved=dict(old, agreed_price=0, expedited=False, memo=""), notices=[])
        yield "", dict(saved=saved, edits=edits), dict(
            saved=dict(saved, quantity=3, expedited=False), notices=notices)
        upgrade = """@dataclass
class Dispatch(Dispatch):
    bay: str = "main"
    quote_id: str = ""

EDITABLE.add("bay")"""
        patch = [dict(id=1, changes={"bay": "west"}), dict(id=2, changes={"quote_id": "bad"})]
        yield upgrade, dict(saved=old, edits=patch), dict(
            saved=dict(old, agreed_price=0, expedited=False, memo="", bay="west", quote_id=""),
            notices=[dict(to="A", units=2, rush=False)])
        yield upgrade, dict(saved=dict(saved, quote_id="Q"), edits=edits), dict(
            saved=dict(saved, quantity=3, expedited=False, quote_id="Q", bay="main"), notices=notices)
    else:
        payment = dict(reference="订单", cents=-120, currency="EUR", internal_id="billing")
        wire = dict(id="订单", amount=-120, currency="EUR")
        yield "", [], []
        yield "", [payment, dict(payment, cents=0)], [wire, dict(wire, amount=0)]
        yield '    risk_score: int = 0', [dict(payment, risk_score=80)], [wire]


def passes(work, task, data, expected):
    # Model output runs offline with only its two source files and the system runtime.
    cmd = [
        "prlimit", "--as=268435456", "--cpu=3", "--fsize=1048576", "--",
        "bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64", "--ro-bind", str(work), "/work",
        "--chdir", "/work", "/usr/bin/python3", "-ESB", "app.py",
    ]
    with tempfile.TemporaryFile() as output:
        try:
            run = subprocess.run(cmd, input=json.dumps(data).encode(), stdout=output,
                                 stderr=subprocess.DEVNULL, timeout=5)
            if run.returncode:
                return False
            output.seek(0)
            text = output.read().decode()
            if task == "export":
                return list(csv.reader(io.StringIO(text))) == expected
            return json.dumps(json.loads(text), sort_keys=True) == json.dumps(expected, sort_keys=True)
        except (ValueError, csv.Error, subprocess.TimeoutExpired):
            return False


def score(task, source):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "app.py").write_text(source)
        domain = (HERE / task / "domain.py").read_text()
        results = {False: [], True: []}
        for change, data, expected in cases(task):
            (work / "domain.py").write_text(domain + "\n" + change + "\n")
            results[bool(change)].append(passes(work, task, data, expected))
        return all(results[False]), all(results[True])


def replay(path):
    for task in TASKS:
        current, future = score(task, (HERE / task / "app.py").read_text())
        if not current or future != (task == "receipt"):
            raise RuntimeError(f"Fixture or sandbox check failed: {task}")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    expected = {(t, i, a) for t in TASKS for i in TRIALS for a in ARMS}
    if len(rows) != len(expected) or {(r["task"], r["trial"], r["arm"]) for r in rows} != expected:
        raise ValueError("Expected exactly three complete pairs per task")
    if any(r["model"] != MODEL for r in rows):
        raise ValueError(f"Expected {MODEL} for both arms")
    print("task trial arm current next lines seconds output_tokens")
    for row in rows:
        source = row["source"]
        row["current"], row["next"] = score(row["task"], source)
        row["lines"] = len(source.splitlines())
        print(row["task"], row["trial"], row["arm"], row["current"], row["next"],
              row["lines"], row["seconds"], row["output_tokens"])
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        total_input = sum(r["input_tokens"] + r["cache_read"] + r["cache_write"] for r in group)
        print(arm, "runs", len(group), "both passed", sum(r["current"] and r["next"] for r in group),
              "lines", sum(r["lines"] for r in group), "input incl. cache", total_input,
              "output", sum(r["output_tokens"] for r in group), "median seconds", median(r["seconds"] for r in group))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--collect", action="store_true", help="Start 24 live Claude Code sessions")
    args = parser.parse_args()
    if args.collect:
        collect_all(args.archive)
    replay(args.archive)
