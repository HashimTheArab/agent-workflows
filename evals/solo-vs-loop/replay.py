"""Recheck the archived Click patches in a disposable environment."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


def check(repo, task, source, tests, patch=""):
    with tempfile.TemporaryDirectory() as work:
        for ref, paths in [(source, ["src", "pyproject.toml"]), (tests, ["tests"])]:
            archive = subprocess.check_output(["git", "-C", repo, "archive", ref, *paths])
            subprocess.run(["tar", "-xf", "-"], cwd=work, input=archive, check=True)
        if patch:
            subprocess.run(["git", "apply", "-"], cwd=work, input=patch, text=True, check=True)
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--junitxml=report.xml", *task["suites"]],
            cwd=work,
            env=dict(
                os.environ, PYTHONPATH="src", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS=""
            ),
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
    parser.add_argument("archive", nargs="?", type=Path, default=Path(__file__).resolve().with_name("results.jsonl"))
    args = parser.parse_args()
    repo = args.click
    tasks = [json.loads(line) for line in args.archive.read_text().splitlines()]
    if len(tasks) != 6 or len({task["case"] for task in tasks}) != 6:
        sys.exit("Expected six distinct Click cases")
    versions = (("solo", "final"), ("loop", "draft"), ("loop", "final"))
    for task in tasks:
        case = task["case"]
        base, ref = task["base"], task["reference"]
        print(case, "base / base with reference tests / reference", flush=True)
        if (
            check(repo, task, base, base)["failed"]
            or not check(repo, task, base, ref)["failed"]
            or check(repo, task, ref, ref)["failed"]
        ):
            sys.exit(f"{case}: calibration failed")
        for arm, stage in versions:
            saved = task[arm][stage]
            print(case, arm, stage, flush=True)
            patch = saved["patch"]
            visible = check(repo, task, base, base, patch + saved["tests"])
            held_out = check(repo, task, base, ref, patch)
            if visible != saved["visible"] or held_out != saved["checks"]:
                sys.exit(f"{case} {arm} {stage}: outcome changed")


if __name__ == "__main__":
    main()
