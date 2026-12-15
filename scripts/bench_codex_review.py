"""Measure checkout writes from the independent review worker on Linux."""

import os
import random
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path


REVIEW = Path(__file__).with_name("codex-review.js").resolve()
CODEX = r"""#!/bin/sh
set -e
if [ "$1" = "--self-test" ]; then exit 0; fi
while [ "$#" -gt 0 ]; do
    case "$1" in
        -o) output="$2"; shift ;;
        -C) checkout="$2"; shift ;;
    esac
    shift
done
head=$(git -C "$checkout" rev-parse HEAD)
printf '{"head":"%s","risky":false,"risk":"none","findings":[]}\n' "$head" > "$output"
"""


def benchmark(directory: Path) -> None:
    repo = directory / "repo"
    repo.mkdir()
    stub = directory / "codex"
    stub.write_text(CODEX)
    stub.chmod(0o755)
    try:
        subprocess.run([str(stub), "--self-test"], check=True)
    except PermissionError:
        sys.exit(f"Temporary directory {directory} cannot execute the stub reviewer; set TMPDIR to an executable directory.")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(PATH=f"{directory}{os.pathsep}{os.environ['PATH']}",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=repo, env=env, text=True).strip()

    def commit(message: str) -> str:
        git("add", ".")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    def measure(head: str) -> tuple[int, int]:
        review_dir = repo / ".git" / "codex-review" / f"{head[:12]}-{base[:12]}"
        review_dir.mkdir(parents=True, exist_ok=True)
        command = [
            sys.executable, "-c",
            "import pathlib, subprocess, sys; "
            "r = subprocess.run(sys.argv[1:], stdout=subprocess.DEVNULL); "
            "sys.stdout.write(pathlib.Path('/proc/self/io').read_text()); "
            "sys.exit(r.returncode)",
            "node", str(REVIEW), base, "--now", head,
        ]
        out = subprocess.check_output(command, cwd=repo, env=env, text=True)
        counters = dict(line.split(": ") for line in out.splitlines())
        return int(counters["wchar"]), int(counters["write_bytes"])

    git("init", "-q")
    git("config", "user.name", "Review Benchmark")
    git("config", "user.email", "benchmark@example.com")
    git("commit", "-qm", "base", "--allow-empty")
    base = git("rev-parse", "HEAD")
    random_bytes = random.Random(0).randbytes
    files = [repo / f"file-{index:04}.bin" for index in range(1024)]
    for file in files:
        file.write_bytes(random_bytes(32 * 1024))

    print("32 MiB fixture | 1,024 files | medians of 3 runs per changed-file count")
    print(f"{'Scenario':<24} {'Logical writes (KiB)':>20} {'Accounted writes (KiB)':>23}")

    def show(label: str, samples: list[tuple[int, int]]) -> None:
        logical, accounted = [statistics.median(column) / 1024 for column in zip(*samples)]
        print(f"{label:<24} {logical:20,.1f} {accounted:23,.1f}")

    show("First checkout", [measure(commit("32 MiB fixture"))])
    idle = repo / ".git" / "codex-review-idle"
    for changed in (1, 256):
        reused, fresh = [], []
        for sample in range(3):
            for file in files[:changed]:
                file.write_bytes(random_bytes(32 * 1024))
            head = commit(f"Change {changed} files ({sample + 1})")
            reused.append(measure(head))
            if idle.exists():
                git("worktree", "remove", str(idle))
            fresh.append(measure(head))
        show(f"{changed} changed, fresh", fresh)
        show(f"{changed} changed, reused", reused)


if __name__ == "__main__":
    if sys.platform != "linux" or not Path("/proc/self/io").is_file():
        sys.exit("This benchmark requires Linux with /proc process I/O counters.")
    with tempfile.TemporaryDirectory(prefix="codex-review-bench-") as directory:
        benchmark(Path(directory))
