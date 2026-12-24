"""Runs converge-ops.js prove on real commits; the runner is a script that counts its jobs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "scripts" / "converge-ops.js"
# Prints every test's name and result and keeps going, as the fixer is told to.
CHECK = "s=0; for t in tests/*.sh; do if bash $t; then echo \"ok $t\"; else echo \"FAIL $t\"; s=1; fi; done; exit $s"

# Only Linux can tell which proof a detached process belongs to.
FINDS_DETACHED = Path("/proc/self/environ").exists()


@unittest.skipUnless(shutil.which("node") and shutil.which("git"), "needs node and git")
class ProveTest(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.wt = self.tmp / "wt"
        self.wt.mkdir()
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q", "-b", "main")
        self.git("config", "diff.noprefix", "true")
        self.runner = self.tmp / "runner"
        self.runner.write_text(f'#!/bin/sh\necho job >> {self.tmp}/jobs\nexec "$@"\n')
        self.runner.chmod(0o755)
        self.before = self.commit({"calc.sh": "echo 4\n", "tests/old.sh": "true\n"})

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", self.wt, "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, env=self.env,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict[str, str | bytes | None]) -> str:
        for name, text in files.items():
            path = self.wt / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD")

    def start(self, head: str, paths: list[str], command: str = CHECK, runner: str | None = None) -> subprocess.Popen:
        spec = {"before": self.before, "head": head, "command": command, "paths": paths, "runner": str(self.runner) if runner is None else runner}
        return subprocess.Popen(["node", OPS, "prove", json.dumps(spec)], cwd=self.wt, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def prove(self, head: str, paths: list[str], **kw) -> dict:
        out, err = self.start(head, paths, **kw).communicate(timeout=60)
        self.assertTrue(out, err)
        self.assertEqual(self.git("worktree", "list").count("\n"), 0, "the throwaway worktree stays behind")
        self.assertEqual(self.git("status", "--porcelain"), "")
        return json.loads(out)

    def jobs(self) -> int:
        log = self.tmp / "jobs"
        return len(log.read_text().splitlines()) if log.exists() else 0

    def test_one_job_shows_each_check_pass_with_the_fix_and_fail_without_it(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/lib/helper": "calc() { bash calc.sh; }\n",
                            "tests/five.sh": '. tests/lib/helper; [ "$(calc)" = 5 ]\n', "tests/weak.sh": "true\n"})
        paths = ["tests/lib/helper", "tests/five.sh", "tests/weak.sh"]
        first, second = self.start(head, paths), self.start(head, paths)
        got, again = (json.loads(p.communicate(timeout=60)[0]) for p in (first, second))
        self.assertEqual((got["candidate"], got["prior"]), (0, 1))
        self.assertEqual(again, got)
        self.assertEqual(self.prove(head, paths), got)
        self.assertEqual(self.jobs(), 1)
        candidate, prior = Path(got["log"]).read_text().split(f"{got['mark']} prior start")
        self.assertIn("ok tests/five.sh", candidate)
        self.assertIn("FAIL tests/five.sh", prior)
        # The batch fails on the old code, but the log still shows that this check does not cover its fix.
        self.assertIn("ok tests/weak.sh", prior)

    def test_the_prior_run_sees_the_old_files_and_nothing_the_first_run_left(self) -> None:
        self.before = self.commit({"gone.txt": "old\n", "moved.txt": "same\n" * 9, "blob.bin": b"\0old\xff", "tool.sh": "x\n", ".gitignore": "*.db\n", "odd é \"n.txt": "old\n"})
        (self.wt / "tool.sh").chmod(0o755)
        self.commit({"gone.txt": None, "moved.txt": None, "new/moved.txt": "same\n" * 9, "blob.bin": b"\0new\xfe", "added.txt": "a\n", "odd é \"n.txt": "new\n"})
        head = self.commit({"tests/new.sh": "true\n"})
        # The first run edits a tracked file and leaves an untracked and an ignored one behind.
        show = "git ls-files -co | grep -v '^.converge-proof/' | LC_ALL=C sort | while read -r f; do [ ! -f \"$f\" ] || echo \"$([ -x \"$f\" ] && echo x) $(git hash-object \"$f\") $f\"; done; echo junk > left.txt; echo junk > state.db; echo junk > calc.sh"
        got = self.prove(head, ["tests/new.sh"], command=f"git config core.quotePath false; {show}")
        prior = Path(got["log"]).read_text().split(f"{got['mark']} prior start\n")[1].split(f"\n{got['mark']}")[0].splitlines()
        self.git("checkout", "-q", self.before)
        want = []
        for name in sorted([*self.git("-c", "core.quotePath=false", "ls-files", "-z").strip("\0").split("\0"), "tests/new.sh"], key=str.encode):
            blob = self.git("rev-parse", f"{head if name == 'tests/new.sh' else self.before}:{name}")
            want.append(f" {blob} {name}" if '"' not in name else None)
        self.assertEqual([line for line in prior if '"' not in line], [line for line in want if line])

    def test_what_it_cannot_prove_is_left_to_the_checker(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n', "tests/old.sh": None})
        for paths, why in ((["tests/old.sh"], "tests/old.sh is not a file"), (["tests/missing.sh"], "tests/missing.sh is not a file"),
                           (["tests/five.sh", "calc.sh"], "did not finish")):
            with self.subTest(paths=paths):
                self.assertIn(why, self.prove(head, paths, runner="false")["skipped"])
        self.assertEqual(self.jobs(), 0)
        only = self.commit({"tests/more.sh": "true\n"})
        self.before = head
        self.assertIn("nothing besides its checks", self.prove(only, ["tests/more.sh"])["skipped"])
        (self.wt / "link").symlink_to("calc.sh")
        self.assertIn("symlink", self.prove(self.commit({"tests/z.sh": "true\n"}), ["tests/z.sh"])["skipped"])

    def test_a_dead_worker_is_reported_and_never_started_twice(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n'})
        kill = f"kill -9 $(cat ../converge-proof-*/pid); trap '' TERM; echo $$ > {self.tmp}/test.pid; sleep 60; sleep 60"
        for _ in range(2):
            got = json.loads(self.start(head, ["tests/five.sh"], command=kill).communicate(timeout=30)[0])
            self.assertIn("worker stopped", got["skipped"])
            self.assertEqual(self.git("worktree", "list").count("\n"), 0)
            with self.assertRaises(ProcessLookupError):
                os.kill(int((self.tmp / "test.pid").read_text()), 0)
        self.assertEqual(self.jobs(), 1)

    def test_a_proof_of_other_tests_replaces_one_left_running(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n'})
        left = self.start(head, ["tests/five.sh"], command=f"echo $$ > {self.tmp}/test.pid; sleep 60; sleep 60")
        while not (self.tmp / "test.pid").exists() or not (self.tmp / "test.pid").read_text().strip():
            self.assertIsNone(left.poll())
            time.sleep(0.05)
        left.kill()
        left.communicate()
        name = next((self.wt / ".git").glob("converge-proof-*")).name
        watchers = [subprocess.Popen(["sh", "-c", f"sleep 60; : {text}"], start_new_session=True) for text in (f"bash .converge-proof/run.sh {name}", f"{name}/log",
                    f"grep {name.replace('-', '_').upper()}=1 ")]
        for watcher in watchers:
            self.addCleanup(watcher.wait)
            self.addCleanup(os.killpg, watcher.pid, 9)
        got = self.prove(head, ["tests/five.sh"])
        self.assertEqual([watcher.poll() for watcher in watchers], [None] * 3)
        self.assertEqual((got["candidate"], got["prior"]), (0, 1))
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.tmp / "test.pid").read_text()), 0)

    def test_tests_are_stopped_when_the_script_that_runs_them_cannot(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n'})
        stay = "echo $$ > {pid}; sleep 60; sleep 60"
        for signal, then in (("STOP", stay), ("KILL", stay), *([("STOP", "sleep 60 & echo $! > {pid}")] if FINDS_DETACHED else [])):
            with self.subTest(signal=signal, then=then):
                pid = self.tmp / f"{signal}{len(then)}.pid"
                command = f"trap '' TERM; kill -{signal} $(pgrep -o -f \"run.sh $(basename ../converge-proof-*)\"); {then.format(pid=pid)}"
                stuck = self.start(head, ["tests/five.sh"], command=command)
                while not pid.exists() or not pid.read_text().strip():
                    self.assertIsNone(stuck.poll())
                    time.sleep(0.05)
                if signal == "KILL":
                    self.assertIn("did not finish", json.loads(stuck.communicate(timeout=30)[0])["skipped"])
                else:
                    time.sleep(0.5)
                    stuck.kill()
                    stuck.communicate()
                    self.assertEqual(self.prove(head, ["tests/five.sh"])["prior"], 1)
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(pid.read_text()), 0)

    def test_the_same_proof_in_another_worktree_is_left_alone(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n'})
        other = self.tmp / "other"
        self.git("worktree", "add", "-q", "--detach", str(other), head)
        # One proof ends while the other's tests are running; those go on only after that.
        command = (f"if [ -e ../mine ] || mkdir {self.tmp}/one 2> /dev/null; then touch ../mine; until [ -e {self.tmp}/two ]; do sleep 0.05; done; "
                   f"else touch {self.tmp}/two; until [ -e {self.tmp}/ended ]; do sleep 0.05; done; fi; bash tests/five.sh")
        spec = json.dumps({"before": self.before, "head": head, "command": command, "paths": ["tests/five.sh"], "runner": str(self.runner)})
        both = [subprocess.Popen(["node", OPS, "prove", spec], cwd=wt, env=self.env, stdout=subprocess.PIPE, text=True) for wt in (self.wt, other)]
        while all(proof.poll() is None for proof in both):
            time.sleep(0.05)
        (self.tmp / "ended").touch()
        for proof in both:
            got = json.loads(proof.communicate(timeout=60)[0])
            self.assertEqual((got.get("candidate"), got.get("prior")), (0, 1), got)

    def test_the_first_run_cannot_reach_the_second(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n'})
        self.git("branch", "other", self.before)
        # It leaves a process and a detached one running, commits, and checks out a branch.
        detach = f"python3 -c 'import os, time; os.setsid(); time.sleep(60)' & echo $! >> {self.tmp}/server.pid; " if FINDS_DETACHED else ""
        leave = (f'for pid in $(cat {self.tmp}/server.pid 2> /dev/null); do if kill -0 $pid 2> /dev/null; then echo reached; fi; done; '
                 f"sleep 60 & echo $! > {self.tmp}/server.pid; {detach}sleep 1; git -c user.name=t -c user.email=t@t commit -q --allow-empty -m x; git rev-parse HEAD~1; bash tests/five.sh; git checkout -q other")
        got = self.prove(head, ["tests/five.sh"], command=leave)
        self.assertEqual((got["candidate"], got["prior"]), (0, 1))
        log = Path(got["log"]).read_text()
        self.assertNotIn("reached", log)
        self.assertEqual(log.count(head), 2)
        self.assertEqual(self.git("rev-parse", "other"), self.before)

    def test_a_worker_stuck_before_the_job_is_stopped_at_the_limit(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n'})
        hook = self.wt / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\necho $$ > {self.tmp}/hook.pid\nsleep 60\nsleep 60\n")
        hook.chmod(0o755)
        waiting = self.start(head, ["tests/five.sh"])
        while not (self.tmp / "hook.pid").exists() or not (self.tmp / "hook.pid").read_text().strip():
            self.assertIsNone(waiting.poll())
            time.sleep(0.05)
        hours_ago = time.time() - 3 * 3600
        os.utime(next((self.wt / ".git").glob("converge-proof-*/pid")), (hours_ago, hours_ago))
        self.assertIn("worker stopped", json.loads(waiting.communicate(timeout=30)[0])["skipped"])
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.tmp / "hook.pid").read_text()), 0)
        self.assertEqual(self.jobs(), 0)

    def test_a_saved_number_that_now_belongs_to_another_program_is_left_alone(self) -> None:
        head = self.commit({"calc.sh": "echo 5\n", "tests/five.sh": '[ "$(bash calc.sh)" = 5 ]\n'})
        other = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        old = self.wt / ".git" / "converge-proof-0123456789abcdef"
        old.mkdir()
        (old / "pid").write_text(str(other.pid))
        self.assertEqual(self.prove(head, ["tests/five.sh"])["prior"], 1)
        self.assertIsNone(other.poll())
        self.assertFalse(old.exists())


if __name__ == "__main__":
    unittest.main()
