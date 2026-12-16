"""Recheck the archived Click patches in a disposable environment."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent


def check(repo, task, source, tests, patch=""):
    with tempfile.TemporaryDirectory() as work:
        for ref, paths in [(source, ["src", "pyproject.toml"]), (tests, ["tests"])]:
            archive = subprocess.check_output(["git", "-C", repo, "archive", ref, *paths])
            subprocess.run(["tar", "-xf", "-"], cwd=work, input=archive, check=True)
        if patch:
            subprocess.run(["git", "apply", "-"], cwd=work, input=patch, text=True, check=True)
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--junitxml=report.xml", *task["suites"]],
            cwd=work, env=dict(os.environ, PYTHONPATH="src", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"),
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        if run.returncode not in (0, 1):
            sys.exit(run.stdout)
        suite = ET.parse(Path(work) / "report.xml").find("testsuite")
        failures = sorted(
            test.get("classname") + "." + test.get("name")
            for test in suite.findall("testcase") if test.find("failure") is not None
        )
        total, skipped = int(suite.get("tests")), int(suite.get("skipped"))
        if int(suite.get("errors")) or total == skipped or bool(run.returncode) != bool(failures):
            sys.exit(run.stdout)
        result = dict(passed=total - skipped - len(failures), skipped=skipped, failed=failures)
        print(result, flush=True)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("click", help="Local Click repository containing the pinned commits")
    tasks = json.loads((HERE / "tasks.json").read_text())
    parser.add_argument("--case", choices=[t["case"] for t in tasks])
    args = parser.parse_args()
    rows = [json.loads(line) for line in (HERE / "results.jsonl").read_text().splitlines()]
    for task in tasks:
        case = task["case"]
        if args.case and case != args.case:
            continue
        base, ref = task["base"], task["reference"]
        print(case, "base / base with reference tests / reference", flush=True)
        if (
            check(args.click, task, base, base)["failed"]
            or not check(args.click, task, base, ref)["failed"]
            or check(args.click, task, ref, ref)["failed"]
        ):
            sys.exit(f"{case}: calibration failed")
        for arm in ("solo", "loop"):
            row, = [r for r in rows if r["case"] == case and r["arm"] == arm]
            for stage in ("draft", "final"):
                if stage in row:
                    print(case, arm, stage, flush=True)
                    saved = row[stage]
                    patch = saved["patch"]
                    visible = check(args.click, task, base, base, patch + saved["tests"])
                    held_out = check(args.click, task, base, ref, patch)
                    if visible != saved["visible"] or held_out != saved["checks"]:
                        sys.exit(f"{case} {arm} {stage}: outcome changed")


if __name__ == "__main__":
    main()
