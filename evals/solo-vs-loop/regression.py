"""Runs the regression tests review added in the loop arm against every version of the source."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def run(repo, row, source, patch, files, name):
    with tempfile.TemporaryDirectory() as work:
        for ref, paths in [(source, ["src", "pyproject.toml"]), (row["base"], ["tests"])]:
            archive = subprocess.check_output(["git", "-C", repo, "archive", ref, *paths])
            subprocess.run(["tar", "-xf", "-"], cwd=work, input=archive, check=True)
        for change in filter(None, [patch, row["loop"]["final"]["tests"]]):
            subprocess.run(["git", "apply", "-"], cwd=work, input=change, text=True, check=True)
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-rf", "--tb=no", *files, "-k", name], cwd=work, text=True, capture_output=True,
            env=dict(os.environ, PYTHONPATH="src", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="", COLUMNS="200"),
        )
        if result.returncode not in (0, 1):
            sys.exit(result.stdout + result.stderr)
        return result.stdout.strip().splitlines()


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("click", help="Local Click repository containing the pinned commits")
parser.add_argument("-v", action="store_true", help="List each failing test")
args = parser.parse_args()
for line in Path(__file__).resolve().with_name("results.jsonl").read_text().splitlines():
    row = json.loads(line)
    commands = [re.search(r"pytest -q (.*?) -k (\w+)\)$", fix) for fix in row["loop"]["review"]["fixed"]]
    for files, name in dict.fromkeys((c[1], c[2]) for c in commands if c):
        for version, source, patch in [
            ("solo", row["base"], row["solo"]["final"]["patch"]),
            ("loop draft", row["base"], row["loop"]["draft"]["patch"]),
            ("loop final", row["base"], row["loop"]["final"]["patch"]),
            ("upstream", row["reference"], ""),
        ]:
            output = run(args.click, row, source, patch, files.split(), name)
            print(f"{row['case']:10} {name:42} {version:11} {output[-1]}", flush=True)
            for entry in output if args.v else []:
                if entry.startswith("FAILED"):
                    print("   ", entry)
