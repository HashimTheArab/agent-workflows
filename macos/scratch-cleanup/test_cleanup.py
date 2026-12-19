import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path

import cleanup


class Prune(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.task = self.root / "check.abc123"
        self.project = self.task / "web"
        self.deps = self.project / "node_modules"
        self.deps.mkdir(parents=True)
        (self.project / "package.json").touch()
        (self.project / "pnpm-lock.yaml").touch()
        (self.deps / ".modules.yaml").touch()

    def age(self):
        for path in [self.task, *self.task.rglob("*")]:
            os.utime(path, (1, 1), follow_symlinks=False)

    def prune(self, linked=False, apply=True):
        cleanup.prune(self.root, linked, apply)

    def test_only_generated_files(self):
        build = self.project / "apps/web/.next"
        build.mkdir(parents=True)
        (build / "build-manifest.json").touch()
        proof = self.task / "evidence.txt"
        proof.touch()
        self.age()
        self.prune(apply=False)
        self.assertTrue(self.deps.exists())
        self.prune()
        self.assertFalse(self.deps.exists())
        self.assertFalse(build.exists())
        self.assertTrue(proof.exists())
        self.assertTrue((self.project / "package.json").exists())

    def test_active_pinned_recent_and_non_random(self):
        self.age()
        with (self.project / "package.json").open():
            self.prune()
        self.assertTrue(self.deps.exists())
        (self.task / ".keep").touch()
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())
        (self.task / ".keep").unlink()
        self.age()
        (self.project / "package.json").touch()
        self.prune()
        self.assertTrue(self.deps.exists())
        self.age()
        project = self.task.rename(self.root / "my-project")
        self.prune()
        self.assertTrue((project / "web/node_modules").exists())

    def test_symlink_or_nested_checkout(self):
        saved = self.deps.rename(self.root / "outside")
        self.deps.symlink_to(saved)
        self.age()
        self.prune()
        self.assertTrue(saved.exists())
        self.deps.unlink()
        saved.rename(self.deps)
        (self.deps / "local/.git").mkdir(parents=True)
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())

    def test_tracked_file_and_primary_checkout(self):
        subprocess.run(["git", "init", "-q",self.project], check=True)
        subprocess.run(["git", "-C",self.project,"add", "-f", "node_modules/.modules.yaml"], check=True)
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())
        self.prune(linked=True)
        self.assertTrue(self.deps.exists())

    def test_linked_checkout(self):
        source = self.root / "source"
        subprocess.run(["git", "init", "-q", source], check=True)

        def git(*args):
            subprocess.run(["git", "-C", source, "-c", "user.name=Test",
                            "-c", "user.email=test@example.org", *args], check=True)

        (source / ".gitignore").write_text("node_modules/\n")
        (source / "package.json").touch()
        (source / "bun.lock").touch()
        git("add", ".")
        git("commit", "-qm", "fixture")
        clone = self.root / "check"
        git("worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        git("worktree", "lock", clone)
        for path in [clone, *clone.rglob("*")]:
            os.utime(path, (1, 1))
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        git("worktree", "unlock", clone)
        (clone / "package.json").write_text("local change")
        os.utime(clone / "package.json", (1, 1))
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        (clone / "package.json").write_text("")
        os.utime(clone / "package.json", (1, 1))
        self.prune(linked=True)
        self.assertFalse(deps.exists())
        self.assertTrue((clone / ".git").exists())

    def test_agent_runs_on_directory_changes_without_a_timer(self):
        job = cleanup.job(self.root / "cleanup.py", self.root, [])
        self.assertEqual(job["WatchPaths"], [str(self.root)])
        self.assertTrue(job["RunAtLoad"])
        self.assertFalse({"StartInterval", "StartCalendarInterval", "KeepAlive"} & job.keys())
        self.assertIn("--apply", job["ProgramArguments"])
        plistlib.dumps(job)


if __name__ == "__main__":
    unittest.main()
