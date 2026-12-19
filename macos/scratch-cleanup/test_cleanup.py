import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cleanup


def git(project, *args):
    subprocess.run(["git", "-C", project, "-c", "user.name=Test",
                    "-c", "user.email=test@example.org", *args], check=True)


def commit_project(project, *, ignore_deps=False):
    git(project, "init", "-q")
    if ignore_deps:
        (project / ".gitignore").write_text("node_modules/\n")
        git(project, "add", ".")
    else:
        git(project, "add", "-f", ".")
    git(project, "commit", "-qm", "fixture")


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

    def test_tracked_file(self):
        git(self.project, "init", "-q")
        git(self.project, "add", "-f", "node_modules/.modules.yaml")
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())
        self.prune(linked=True)
        self.assertTrue(self.deps.exists())
        git(self.project, "add", "-f", ".")
        git(self.project, "commit", "-qm", "fixture")
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())

    def test_primary_checkout(self):
        commit_project(self.project, ignore_deps=True)
        self.age()
        cleanup.prune(self.task, linked=True, apply=True)
        self.assertTrue(self.deps.exists())

    def test_tracked_file_with_different_case(self):
        mixed = self.deps.rename(self.project / "Node_Modules")
        if not self.deps.exists():
            self.skipTest("Requires a case-insensitive volume")
        tracked = mixed / "patch.js"
        tracked.touch()
        commit_project(self.project)
        self.age()
        self.prune()
        self.assertTrue(tracked.exists())

    def test_tracked_app_with_unicode_case_change(self):
        (self.deps / ".modules.yaml").unlink()
        app = self.project / "apps/École"
        build = app / ".next"
        build.mkdir(parents=True)
        if not (app.parent / "école").exists():
            self.skipTest("Requires a case-insensitive volume")
        tracked = build / "build-manifest.json"
        tracked.touch()
        (self.project / ".gitignore").write_text(".next/\n")
        commit_project(self.project)
        app.rename(app.parent / "école")
        self.age()
        self.prune()
        self.assertTrue(tracked.exists())

    def test_nested_linked_checkout(self):
        commit_project(self.project, ignore_deps=True)
        nested = self.deps / "local"
        git(self.project, "worktree", "add", "-q", "--detach", nested)
        edit = nested / "package.json"
        edit.write_text("local change")
        self.age()
        self.prune()
        self.assertTrue((nested / ".git").is_file())
        self.assertEqual(edit.read_text(), "local change")

    def test_app_checkout(self):
        app = self.project / "apps/web"
        build = app / ".next"
        build.mkdir(parents=True)
        tracked = build / "build-manifest.json"
        tracked.touch()
        commit_project(app)
        self.age()
        self.prune()
        self.assertTrue(tracked.exists())
        self.assertFalse(self.deps.exists())

    def test_bare_git_repository(self):
        bare = self.deps / "local.git"
        source = self.root / "source"
        source.mkdir()
        git(source, "init", "-q")
        git(source, "commit", "--allow-empty", "-qm", "private")
        git(source, "clone", "--bare", "-q", source, bare)
        self.age()
        self.prune()
        self.assertTrue((bare / "HEAD").exists())

    def test_pin_during_final_scan(self):
        self.age()
        scan = cleanup.old_tree

        def pin(path, *args):
            result = scan(path, *args)
            if path == self.deps and len(args) == 3:
                (self.task / ".keep").touch()
            return result

        with patch.object(cleanup, "old_tree", side_effect=pin):
            self.prune()
        self.assertTrue((self.task / ".keep").exists())
        self.assertTrue(self.deps.exists())

    def test_refresh_during_idle_check(self):
        output = self.deps / "pkg/index.js"
        output.parent.mkdir()
        output.touch()
        self.age()

        def refresh(task):
            output.write_text("new")
            return False

        with patch.object(cleanup, "busy", side_effect=refresh) as idle:
            self.prune()
        idle.assert_called_once_with(self.task)
        self.assertTrue(output.exists())

    def test_yarn(self):
        (self.project / "pnpm-lock.yaml").rename(self.project / "yarn.lock")
        (self.deps / ".modules.yaml").unlink()
        (self.deps / ".bin").mkdir()
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        self.prune()
        self.assertFalse(self.deps.exists())
        self.assertFalse(build.exists())

    def test_linked_checkout(self):
        source = self.root / "source"
        source.mkdir()
        (source / "package.json").touch()
        (source / "bun.lock").touch()
        commit_project(source, ignore_deps=True)
        clone = self.root / "check"
        git(source, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        git(source, "worktree", "lock", clone)
        for path in [clone, *clone.rglob("*")]:
            os.utime(path, (1, 1))
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        git(source, "worktree", "unlock", clone)
        (clone / "package.json").write_text("local change")
        os.utime(clone / "package.json", (1, 1))
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        (clone / "package.json").write_text("")
        os.utime(clone / "package.json", (1, 1))
        git(source, "config", "status.showUntrackedFiles", "no")
        pending = clone / "pending.js"
        pending.touch()
        os.utime(pending, (1, 1))
        os.utime(clone, (1, 1))
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        pending.unlink()
        os.utime(clone, (1, 1))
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
