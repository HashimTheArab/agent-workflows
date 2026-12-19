import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import chdir, contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

import cleanup


def git(project, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.check_output(["git", "-C", project, "-c", "user.name=Test",
                                    "-c", "user.email=test@example.org", "-c", "commit.gpgSign=false",
                                    "-c", "core.hooksPath=/dev/null", *args], env=env, text=True)


def commit_project(project, *, ignore_deps=False):
    git(project, "init", "-q")
    if ignore_deps:
        (project / ".gitignore").write_text("node_modules/\n")
        git(project, "add", ".")
    else:
        git(project, "add", "-f", ".")
    git(project, "commit", "-qm", "fixture")


def age_worktree(clone, stamp=1):
    admin = git(clone, "rev-parse", "--absolute-git-dir")
    for root in (clone, Path(admin.strip())):
        for path in [root, *root.rglob("*")]:
            os.utime(path, (stamp, stamp))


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

    def test_active_unicode_task_in_c_locale(self):
        self.age()
        task = self.task.rename(self.root / "école.abc123")
        deps = task / "web/node_modules"
        with patch.dict(os.environ, LC_ALL="C"), (deps / ".modules.yaml").open():
            self.prune()
        self.assertTrue(deps.exists())
        self.prune()
        self.assertFalse(deps.exists())

    def test_live_script_launched_from_outside_task(self):
        (self.project / "server.py").write_text("import sys\nprint('ready', flush=True)\nsys.stdin.read()\n")
        self.age()
        task = self.task.rename(self.root / "école.abc123")
        deps = task / "web/node_modules"
        with subprocess.Popen([sys.executable, "-I", task / "web/server.py"], cwd=self.root,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
            self.assertEqual(server.stdout.readline(), b"ready\n")
            with patch.dict(os.environ, LC_ALL="C"):
                self.prune()
            self.assertTrue(deps.exists())
        self.prune()
        self.assertFalse(deps.exists())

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

    def test_relative_roots(self):
        commit_project(self.project, ignore_deps=True)
        clone = self.root / "trees/linked"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        self.age()
        age_worktree(clone)
        with chdir(self.root):
            with patch("sys.argv", ["cleanup.py", ".", "trees"]), patch("builtins.print") as report:
                cleanup.main()
            report.assert_any_call("Would remove", self.deps, flush=True)
            report.assert_any_call("Would remove", deps, flush=True)
            self.assertTrue(self.deps.exists() and deps.exists())
            with patch("sys.argv", ["cleanup.py", "--apply", ".", "trees"]):
                cleanup.main()
        self.assertFalse(self.deps.exists() or deps.exists())

    def test_overlapping_roots(self):
        commit_project(self.project, ignore_deps=True)
        primary = self.project.rename(self.task / "site.staging")
        self.age()
        for scratch in (self.task, self.root):
            args = ["cleanup.py", "--apply", str(scratch), str(self.task)]
            with self.subTest(scratch=scratch), patch("sys.argv", args):
                cleanup.main()
                self.assertTrue((primary / "node_modules").exists())

    def test_looping_parent(self):
        loop = self.root / "loop"
        loop.symlink_to(loop)
        self.age()
        resolve = Path.resolve

        def check(path):
            if path == loop:
                raise RuntimeError("symlink loop")
            return resolve(path)

        with patch.object(Path, "resolve", check), patch("builtins.print"):
            cleanup.prune(self.root, False, True, [loop])
        self.assertTrue(self.deps.exists())

    def test_unreadable_parent(self):
        commit_project(self.project, ignore_deps=True)
        blocked = self.root / "blocked"
        blocked.mkdir()
        clone = self.root / "trees/linked"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        age_worktree(clone)
        iterdir = Path.iterdir

        def read(path):
            if path == blocked:
                raise PermissionError(path)
            return iterdir(path)

        args = ["cleanup.py", "--apply", str(self.root), str(blocked), str(clone.parent)]
        with patch("sys.argv", args), patch.object(Path, "iterdir", read), patch("builtins.print") as report:
            cleanup.main()
        report.assert_any_call("Skipped", blocked, unittest.mock.ANY, file=sys.stderr)
        self.assertFalse(deps.exists())

    def test_unavailable_git_metadata(self):
        (self.project / ".git").symlink_to(self.root / "missing")
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())

    def test_git_fixture_ignores_inherited_repository(self):
        other = self.root / "unrelated"
        other.mkdir()
        git(other, "init", "-q")
        (other / "untracked").touch()
        with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other)):
            git(self.project, "init", "-q")
            git(self.project, "add", "-f", ".")
        self.assertTrue((self.project / ".git").is_dir())
        self.assertFalse(git(other, "ls-files"))

    def test_edit_while_rechecking_output(self):
        commit_project(self.project, ignore_deps=True)
        self.age()
        source = self.project / "package.json"
        scan = cleanup.old_tree
        checked_sources = False

        def save(path, *args):
            nonlocal checked_sources
            if checked_sources and path == self.deps / ".modules.yaml":
                source.write_text("modified")
            result = scan(path, *args)
            if path == self.task and status.call_count >= 2:
                checked_sources = True
            return result

        with patch.object(cleanup, "dirty", wraps=cleanup.dirty) as status, \
                patch.object(cleanup, "old_tree", side_effect=save):
            self.prune()
        self.assertEqual(source.read_text(), "modified")
        self.assertTrue(self.deps.exists())

    def test_live_script_via_symlink(self):
        self.check_live_script(self.root / "alias")

    def test_live_script_via_spaced_symlink(self):
        self.check_live_script(self.root / "server alias")

    def test_live_relative_script(self):
        self.check_live_script(self.project.relative_to(self.root))

    def test_live_relative_require(self):
        self.check_preload("--require", "bootstrap.cjs")

    def test_live_relative_bun_preload(self):
        self.check_preload("--preload", "bootstrap.js")

    def test_live_relative_import(self):
        self.check_preload("--import", "server.mjs")

    def test_live_relative_loader(self):
        self.check_preload("--loader", "loader.mjs")

    def test_live_relative_experimental_loader(self):
        self.check_preload("--experimental-loader", "loader.mjs")

    def test_live_encoded_import(self):
        alias = self.root / "server alias"
        alias.symlink_to(self.project)
        self.check_preload("--import", "boot.mjs", (alias / "boot.mjs").as_uri())

    def test_live_node_options(self):
        self.check_node_options("server alias", '--no-warnings --require="./server alias/boot.cjs"')

    def test_node_options_backslash(self):
        self.check_node_options(r"server\alias", r"--require=./server\alias/boot.cjs")

    def check_node_options(self, name, options):
        alias = self.root / name
        alias.symlink_to(self.project)
        (self.project / "boot.cjs").touch()
        self.age()
        wait = "import sys; print('ready', flush=True); sys.stdin.read()"
        with subprocess.Popen([sys.executable, "-I", "-c", wait], cwd=self.root,
                              env=dict(os.environ, NODE_OPTIONS=options),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
            self.assertEqual(server.stdout.readline(), b"ready\n")
            self.prune()
            self.assertTrue(self.deps.exists())
        self.prune()
        self.assertFalse(self.deps.exists())

    def check_preload(self, option, name, url=None):
        script = self.project / name
        script.touch()
        self.age()
        arg = url or f"./{script.relative_to(self.root)}"
        flag = f"{option}={arg}"
        wait = "import sys; print('ready', flush=True); sys.stdin.read()"
        with subprocess.Popen([sys.executable, "-I", "-c", wait, flag], cwd=self.root,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
            self.assertEqual(server.stdout.readline(), b"ready\n")
            self.prune()
            self.assertTrue(self.deps.exists())
        self.prune()
        self.assertFalse(self.deps.exists())

    def check_live_script(self, alias):
        (self.project / "alias.py").write_text("import sys\nprint('ready', flush=True)\nsys.stdin.read()\n")
        self.age()
        if alias.is_absolute():
            alias.symlink_to(self.project)
        with subprocess.Popen([sys.executable, "-I", alias / "alias.py"], cwd=self.root,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
            self.assertEqual(server.stdout.readline(), b"ready\n")
            self.prune()
            self.assertTrue(self.deps.exists())
        self.prune()
        self.assertFalse(self.deps.exists())

    def test_closed_write_during_idle_check(self):
        output = self.deps / "cache.js"
        output.touch()
        self.age()

        def refresh(task):
            if check.call_count == 2:
                output.write_text("fresh")
            return False

        with patch.object(cleanup, "busy", side_effect=refresh) as check:
            self.prune()
        self.assertEqual(output.read_text(), "fresh")

    def test_missing_event_confirmation(self):
        self.age()
        with patch.object(cleanup.threading.Event, "wait", return_value=False), patch("builtins.print"):
            self.prune()
        self.assertTrue(self.deps.exists())

    def test_closed_write_during_final_git_check(self):
        self.check_closed_write(self.deps, during=3)

    def test_inherited_git_context(self):
        other = self.root / "other"
        other.mkdir()
        git(other, "init", "-q")
        commit_project(self.project)
        edit = self.deps / ".modules.yaml"
        edit.write_text("local change")
        self.age()
        with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other)):
            self.prune()
        self.assertEqual(edit.read_text(), "local change")

    def test_outer_repository_tracks_output(self):
        tracked = self.project / ".next/build-manifest.json"
        tracked.parent.mkdir()
        tracked.touch()
        (self.project / ".gitignore").write_text(".next/\nnode_modules/\n")
        (self.deps / ".modules.yaml").unlink()
        commit_project(self.task)
        (self.deps / ".modules.yaml").touch()
        git(self.project, "init", "-q")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "inner")
        self.age()
        self.prune()
        self.assertTrue(tracked.exists())
        self.assertFalse(self.deps.exists())

    def test_scratch_subproject(self):
        tracked = self.project / ".next/build-manifest.json"
        tracked.parent.mkdir()
        tracked.touch()
        commit_project(self.task, ignore_deps=True)
        pending = self.task / "pending.js"
        pending.touch()
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())
        pending.unlink()
        self.age()
        self.prune()
        self.assertFalse(self.deps.exists())
        self.assertTrue(tracked.exists())

    def test_dirty_sibling(self):
        other = self.task / "other"
        (other / "node_modules").mkdir(parents=True)
        for name in ("package.json", "pnpm-lock.yaml", "node_modules/.modules.yaml"):
            (other / name).touch()
        dirty, clean = self.task.iterdir()
        for project in (dirty, clean):
            commit_project(project, ignore_deps=True)
        (dirty / "package.json").write_text("local change")
        self.age()
        self.prune()
        self.assertTrue((dirty / "node_modules").exists())
        self.assertFalse((clean / "node_modules").exists())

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

    def test_app_with_shared_lockfile(self):
        app = self.project / "apps/web"
        deps = app / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        (app / "package.json").touch()
        build = app / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        with patch("builtins.print") as report:
            self.prune(apply=False)
        report.assert_any_call("Would remove", deps, flush=True)
        self.assertTrue(deps.exists() and build.exists())
        self.prune()
        self.assertFalse(self.deps.exists() or deps.exists() or build.exists())
        self.assertTrue((app / "package.json").exists())

    def test_pnpm_apps_without_executables(self):
        apps = self.project / "apps"
        packages = (("web", "tiny"), ("admin", "@scope/tiny"))
        for app, name in packages:
            package = self.deps / ".pnpm" / (name.replace("/", "+") + "@1.0.0") / "node_modules" / name
            package.mkdir(parents=True)
            (package / "package.json").touch()
            link = apps / app / "node_modules" / name
            link.parent.mkdir(parents=True)
            (apps / app / "package.json").touch()
            link.symlink_to(os.path.relpath(package, link.parent))
        local = apps / "local/node_modules"
        local.mkdir(parents=True)
        (local / "web").symlink_to(apps / "web")
        self.age()
        with patch("builtins.print") as report:
            self.prune(apply=False)
        for app, name in packages:
            report.assert_any_call("Would remove", apps / app / "node_modules", flush=True)
            self.assertTrue((apps / app / "node_modules" / name).exists())
        self.prune()
        self.assertFalse(self.deps.exists())
        for app, _ in packages:
            self.assertFalse((apps / app / "node_modules").exists())
            self.assertTrue((apps / app / "package.json").exists())
        self.assertTrue((local / "web").is_symlink())

    def test_protected_app_dependencies(self):
        apps = self.project / "apps"
        for name in ("pinned", "tracked", "unmarked"):
            deps = apps / name / "node_modules"
            deps.mkdir(parents=True)
            (deps.parent / "package.json").touch()
            if name != "unmarked":
                (deps / ".modules.yaml").touch()
        (apps / "pinned/.keep").touch()
        commit_project(self.project, ignore_deps=True)
        git(self.project, "add", "-f", "apps/tracked/node_modules/.modules.yaml")
        git(self.project, "commit", "-qm", "tracked dependency")
        self.age()
        self.prune()
        self.assertFalse(self.deps.exists())
        for app in apps.iterdir():
            self.assertTrue((app / "node_modules").exists())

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

    def test_refresh_during_git_check(self):
        output = self.project / ".next/cache/pkg/index.js"
        output.parent.mkdir(parents=True)
        output.touch()
        (self.project / ".next/build-manifest.json").touch()
        self.age()
        clean = cleanup.clean

        def refresh(project, path, *args):
            if path.name == ".next":
                output.write_text("new")
            return clean(project, path, *args)

        with patch.object(cleanup, "clean", side_effect=refresh):
            self.prune()
        self.assertEqual(output.read_text(), "new")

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

    def test_bun_binary_lockfile(self):
        lock = (self.project / "pnpm-lock.yaml").rename(self.project / "bun.lockb")
        (self.deps / ".modules.yaml").unlink()
        (self.deps / ".bin").mkdir()
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        self.prune()
        self.assertFalse(self.deps.exists())
        self.assertFalse(build.exists())
        self.assertTrue(lock.exists())

    def test_bun_without_executables(self):
        (self.deps / ".modules.yaml").unlink()
        (self.deps / ".cache").mkdir()
        (self.deps / "tiny").mkdir()
        manifest = self.deps / "tiny/package.json"
        manifest.write_text('{"name":"tiny","version":"1.0.0"}')
        self.age()
        self.prune()
        self.assertTrue(manifest.exists())
        lock = (self.project / "pnpm-lock.yaml").rename(self.project / "bun.lock")
        self.age()
        with patch("builtins.print") as report:
            self.prune(apply=False)
        report.assert_called_once_with("Would remove", self.deps, flush=True)
        self.assertTrue(manifest.exists())
        self.prune()
        self.assertFalse(self.deps.exists())
        self.assertTrue(lock.exists())

    def test_isolated_bun_without_executables(self):
        (self.project / "pnpm-lock.yaml").rename(self.project / "bun.lock")
        (self.deps / ".modules.yaml").unlink()
        package = self.deps / ".bun/tiny@1.0.0/node_modules/tiny"
        package.mkdir(parents=True)
        (package / "package.json").touch()
        (self.deps / "tiny").symlink_to(package.relative_to(self.deps))
        self.age()
        with patch("builtins.print") as report:
            self.prune(apply=False)
        report.assert_called_once_with("Would remove", self.deps, flush=True)
        self.assertTrue(package.exists())
        self.prune()
        self.assertFalse(self.deps.exists())

    def test_bun_cache_alone_is_not_an_install(self):
        (self.project / "pnpm-lock.yaml").rename(self.project / "bun.lock")
        (self.deps / ".modules.yaml").unlink()
        (self.deps / ".cache").mkdir()
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())

    def test_yarn_node_modules_linker(self):
        lock = (self.project / "pnpm-lock.yaml").rename(self.project / "yarn.lock")
        (self.deps / ".modules.yaml").rename(self.deps / ".yarn-state.yml")
        self.age()
        self.prune()
        self.assertFalse(self.deps.exists())
        self.assertTrue(lock.exists())

    def test_npm_shrinkwrap(self):
        (self.project / "pnpm-lock.yaml").rename(self.project / "npm-shrinkwrap.json")
        (self.deps / ".modules.yaml").rename(self.deps / ".package-lock.json")
        self.age()
        self.prune()
        self.assertFalse(self.deps.exists())
        self.assertTrue((self.project / "npm-shrinkwrap.json").exists())

    def test_yarn_without_executables(self):
        (self.project / "pnpm-lock.yaml").rename(self.project / "yarn.lock")
        (self.deps / ".modules.yaml").rename(self.deps / ".yarn-integrity")
        self.age()
        with patch("builtins.print") as report:
            self.prune(apply=False)
        report.assert_called_once_with("Would remove", self.deps, flush=True)
        self.assertTrue(self.deps.exists())
        self.prune()
        self.assertFalse(self.deps.exists())

    def test_temporary_linked_checkout(self):
        commit_project(self.project, ignore_deps=True)
        clone = self.root / "test.Abc123"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        age_worktree(clone, time.time() - 4 * 86400)
        self.prune()
        self.assertTrue(deps.exists())
        age_worktree(clone)
        self.prune()
        self.assertFalse(deps.exists())

    def test_linked_sibling_in_scratch(self):
        (self.project / ".gitignore").write_text("node_modules/\n.next/\n")
        git(self.project, "init", "-q")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "fixture")
        clone = self.task / "linked"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        build = clone / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        four_days_ago = time.time() - 4 * 86400
        for project in (self.project, clone):
            os.utime(project / "package.json", (four_days_ago, four_days_ago))
        self.prune()
        self.assertTrue(deps.exists())
        self.assertTrue(build.exists())
        self.assertFalse(self.deps.exists())
        self.age()
        self.prune()
        self.assertFalse(deps.exists())
        self.assertFalse(build.exists())

    def test_linked_subproject(self):
        (self.task / ".gitignore").write_text("node_modules/\n.next/\n")
        git(self.task, "init", "-q")
        git(self.task, "add", ".")
        git(self.task, "commit", "-qm", "fixture")
        clone = self.root / "linked"
        git(self.task, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "web/node_modules"
        build = clone / "web/.next"
        (deps / ".bin").mkdir(parents=True)
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        age_worktree(clone)
        with patch("builtins.print") as report:
            self.prune(linked=True, apply=False)
        report.assert_any_call("Would remove", deps, flush=True)
        report.assert_any_call("Would remove", build, flush=True)
        self.assertTrue(deps.exists() and build.exists())
        self.prune(linked=True)
        self.assertFalse(deps.exists() or build.exists())
        self.assertTrue(self.deps.exists())

    def test_ignored_dirty_submodule(self):
        source = self.root / "source"
        source.mkdir()
        (source / "file").touch()
        commit_project(source)
        commit_project(self.project, ignore_deps=True)
        git(self.project, "-c", "protocol.file.allow=always", "submodule", "add", "-q", source, "lib")
        git(self.project, "commit", "-qm", "submodule")
        clone = self.root / "linked"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        git(clone, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        edit = clone / "lib/file"
        edit.write_text("pending")
        for setting in ("dirty", "all"):
            git(self.project, "config", "submodule.lib.ignore", setting)
            age_worktree(clone)
            self.prune(linked=True)
            self.assertTrue(deps.exists())
        for flag in ("assume-unchanged", "skip-worktree"):
            git(clone / "lib", "update-index", "--" + flag, "file")
            self.assertFalse(cleanup.dirty(clone))
            age_worktree(clone)
            self.prune(linked=True)
            self.assertTrue(deps.exists())
            git(clone / "lib", "update-index", "--no-" + flag, "file")
        edit.write_text("")
        git(clone, "update-index", "--assume-unchanged", "lib")
        age_worktree(clone)
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        git(clone, "update-index", "--no-assume-unchanged", "lib")
        age_worktree(clone)
        self.prune(linked=True)
        self.assertFalse(deps.exists())

    def test_assume_unchanged_edit(self):
        self.check_hidden_edit("--assume-unchanged", "h ")

    def test_clean_sparse_checkout(self):
        omitted = self.project / "docs/guide.md"
        omitted.parent.mkdir()
        omitted.touch()
        commit_project(self.project, ignore_deps=True)
        clone = self.root / "linked"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        git(clone, "sparse-checkout", "set", "--cone", "src")
        self.assertFalse((clone / "docs/guide.md").exists())
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        age_worktree(clone)
        self.prune(linked=True)
        self.assertFalse(deps.exists())

    def test_skip_worktree_edit(self):
        self.check_hidden_edit("--skip-worktree", "S ")

    def check_hidden_edit(self, flag, tag):
        commit_project(self.project, ignore_deps=True)
        clone = self.root / "linked"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        git(clone, "update-index", flag, "package.json")
        (clone / "package.json").write_text("edited")
        age_worktree(clone)
        self.assertFalse(git(clone, "status", "--porcelain"))
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        self.assertTrue(git(clone, "ls-files", "-v", "package.json").startswith(tag))

    def test_skip_worktree_in_scratch(self):
        commit_project(self.project, ignore_deps=True)
        git(self.project, "update-index", "--skip-worktree", "package.json")
        (self.project / "package.json").write_text("local override")
        self.assertFalse(git(self.project, "status", "--porcelain"))
        self.assertTrue(git(self.project, "ls-files", "-v", "package.json").startswith("S "))
        self.age()
        self.prune()
        self.assertTrue(self.deps.exists())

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
        age_worktree(clone)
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

    def change_during_scan(self, change):
        commit_project(self.project, ignore_deps=True)
        clone = self.root / "linked"
        git(self.project, "worktree", "add", "-q", "--detach", clone)
        deps = clone / "node_modules"
        deps.mkdir()
        marker = deps / ".modules.yaml"
        marker.touch()
        age_worktree(clone)
        scan = cleanup.old_tree
        inject = Mock(wraps=change)

        def update(path, *args):
            result = scan(path, *args)
            if path == deps and len(args) == 3 and not inject.called:
                inject(clone)
            return result

        with patch.object(cleanup, "old_tree", side_effect=update), patch("builtins.print") as report:
            self.prune(linked=True)
        inject.assert_called_once_with(clone)
        report.assert_not_called()
        self.assertTrue(marker.exists())

    def test_lock_during_scan(self):
        self.change_during_scan(lambda clone: git(self.project, "worktree", "lock", clone))

    def test_stage_during_scan(self):
        self.change_during_scan(lambda clone: git(clone, "add", "-f", "node_modules/.modules.yaml"))

    def test_edit_during_scan(self):
        self.change_during_scan(lambda clone: (clone / "package.json").write_text("local change"))

    def test_save_during_initial_walk(self):
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        source = self.project / "package.json"
        scan = cleanup.old_tree

        def save(path, *args):
            result = scan(path, *args)
            if path == source and not source.read_text():
                source.write_text("edited")
            return result

        with patch.object(cleanup, "old_tree", side_effect=save), patch("builtins.print") as report:
            self.prune()
        self.assertEqual(source.read_text(), "edited")
        self.assertTrue(self.deps.exists() and build.exists())
        report.assert_not_called()

    def test_save_during_first_removal(self):
        self.check_first_removal(lambda: (self.project / "package.json").write_text("edited"))

    def test_workspace_replaced_after_validation(self):
        self.check_replacement(self.task)

    def test_output_replaced_after_validation(self):
        self.check_replacement(self.deps)

    def test_install_after_validation(self):
        self.age()
        watch = cleanup.changes
        fresh = self.deps / "pkg/index.js"

        @contextmanager
        def install(task):
            with watch(task) as modified:
                yield modified
            fresh.parent.mkdir()
            fresh.write_text("new")

        with patch.object(cleanup, "changes", install), patch("builtins.print") as report:
            self.prune()
        self.assertEqual(fresh.read_text(), "new")
        self.assertTrue((self.deps / ".modules.yaml").exists())
        report.assert_not_called()

    def test_rewrite_during_removal(self):
        self.check_install_during_removal(lambda path: path.write_text("new"))

    def test_pin_during_removal(self):
        package = self.deps / "pkg"
        package.mkdir()
        for name in ("one.js", "two.js"):
            (package / name).touch()
        self.age()
        unlink = os.unlink

        def pin(name, **kwargs):
            unlink(name, **kwargs)
            if name in ("one.js", "two.js"):
                (self.task / ".keep").touch()

        with patch.object(os, "unlink", pin), patch("builtins.print") as report:
            self.prune()
        self.assertTrue((self.task / ".keep").exists())
        self.assertEqual(len(list(package.glob("*.js"))), 1)
        report.assert_not_called()

    def test_replacement_during_removal(self):
        staged = self.root / "staged"
        staged.write_text("new")
        os.utime(staged, (1, 1))
        self.check_install_during_removal(staged.replace)

    def check_install_during_removal(self, install):
        package = self.deps / "pkg"
        package.mkdir()
        files = [package / "one.js", package / "two.js"]
        for path in files:
            path.touch()
        self.age()
        unlink = os.unlink
        fresh = None

        def update(name, **kwargs):
            nonlocal fresh
            unlink(name, **kwargs)
            if name in ("one.js", "two.js") and fresh is None:
                fresh = next(path for path in files if path.exists())
                install(fresh)

        with patch.object(os, "unlink", update), patch("builtins.print") as report:
            self.prune()
        self.assertIsNotNone(fresh)
        self.assertEqual(fresh.read_text(), "new")
        report.assert_not_called()

    def check_replacement(self, target):
        self.age()
        watch = cleanup.changes
        saved = self.root / "saved"
        fresh = self.deps / "fresh"

        @contextmanager
        def replace(task):
            with watch(task) as modified:
                yield modified
            target.rename(saved)
            self.deps.mkdir(parents=True)
            fresh.write_text("new")

        with patch.object(cleanup, "changes", replace), patch("builtins.print") as report:
            self.prune()
        self.assertTrue(saved.exists())
        self.assertEqual(fresh.read_text(), "new")
        report.assert_not_called()

    def test_mkdir_during_first_removal(self):
        self.check_first_removal(lambda: (self.project / "run").mkdir())

    def test_rename_during_first_removal(self):
        source = self.project / "src/index.js"
        source.parent.mkdir()
        source.touch()
        self.check_first_removal(lambda: source.rename(source.with_name("main.js")))

    def test_sibling_rename_during_first_removal(self):
        source = self.project / "index.js"
        source.touch()
        self.check_first_removal(lambda: source.rename(source.with_name("main.js")))

    def test_sibling_swap_during_first_removal(self):
        one, two = self.project / "first", self.project / "second"
        one.touch()
        two.touch()

        def swap():
            saved = one.rename(self.project / "temp")
            two.rename(one)
            saved.rename(two)

        self.check_first_removal(swap)

    def test_mixed_case_dependency_with_next(self):
        mixed = self.deps.rename(self.project / "Node_Modules")
        if not self.deps.exists():
            self.skipTest("Requires a case-insensitive volume")
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        self.prune()
        self.assertFalse(mixed.exists())
        self.assertFalse(build.exists())

    def check_first_removal(self, change):
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.age()
        remove = cleanup.remove_generated

        def save(path, expected, pins):
            if path == self.deps:
                change()
            return remove(path, expected, pins)

        with patch.object(cleanup, "remove_generated", side_effect=save):
            self.prune()
        self.assertFalse(self.deps.exists())
        self.assertTrue(build.exists())

    def check_rewrite_during_source_scan(self, target):
        output = target / "pkg/index.js"
        output.parent.mkdir(parents=True)
        output.touch()
        self.age()
        scan = cleanup.old_tree
        rewrite = Mock(side_effect=lambda: output.write_text("new"))

        def update(path, *args):
            if path == self.project / "package.json" and idle.called and not rewrite.called:
                rewrite()
            return scan(path, *args)

        with patch.object(cleanup, "busy", wraps=cleanup.busy) as idle, \
                patch.object(cleanup, "old_tree", side_effect=update), patch("builtins.print") as report:
            self.prune()
        rewrite.assert_called_once()
        self.assertTrue(output.exists())
        self.assertEqual(output.read_text(), "new")
        report.assert_not_called()

    def test_dependency_rewritten_during_source_scan(self):
        self.check_rewrite_during_source_scan(self.deps)

    def test_next_rewritten_during_source_scan(self):
        (self.deps / ".modules.yaml").unlink()
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.check_rewrite_during_source_scan(build)

    def test_save_after_status_during_last_scan(self):
        commit_project(self.project, ignore_deps=True)
        self.age()
        scan = cleanup.old_tree
        saved = self.project / "package.json"

        def update(path, *args):
            result = scan(path, *args)
            if path == self.deps and status.call_count >= 2:
                saved.write_text("edited")
            return result

        with patch.object(cleanup, "dirty", wraps=cleanup.dirty) as status, \
                patch.object(cleanup, "old_tree", side_effect=update):
            self.prune()
        self.assertEqual(saved.read_text(), "edited")
        self.assertTrue(self.deps.exists())

    def test_dependency_opened_during_git_status(self):
        commit_project(self.project, ignore_deps=True)
        self.age()
        marker = self.deps / ".modules.yaml"
        dirty = cleanup.dirty

        def open_after_status(repo):
            result = dirty(repo)
            if status.call_count == 2:
                handle = marker.open("w")
                self.addCleanup(handle.close)
                handle.write("new")
                handle.flush()
            return result

        with patch.object(cleanup, "dirty", side_effect=open_after_status) as status:
            self.prune()
        self.assertEqual(marker.read_text(), "new")

    def check_closed_write(self, target, during=2):
        (self.project / ".gitignore").write_text("node_modules/\n.next/\n")
        git(self.project, "init", "-q")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "fixture")
        output = target / "pkg/index.js"
        output.parent.mkdir(parents=True)
        output.touch()
        self.age()
        dirty = cleanup.dirty

        def rewrite(repo):
            result = dirty(repo)
            if status.call_count == during:
                output.write_text("new")
            return result

        with patch.object(cleanup, "dirty", side_effect=rewrite) as status:
            self.prune()
        self.assertTrue(output.exists())
        self.assertEqual(output.read_text(), "new")

    def test_next_rewrite_during_dependency_check(self):
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.check_closed_write(build, during=1)
        self.assertTrue(self.deps.exists())

    def test_dependency_rewritten_during_status(self):
        self.check_closed_write(self.deps)

    def test_next_rewritten_during_status(self):
        (self.deps / ".modules.yaml").unlink()
        build = self.project / ".next"
        build.mkdir()
        (build / "build-manifest.json").touch()
        self.check_closed_write(build)

    def test_recent_worktree_commit(self):
        commit_project(self.project, ignore_deps=True)
        clone = self.root / "linked"
        git(self.project, "worktree", "add", "-qb", "topic", clone)
        deps = clone / "node_modules"
        (deps / ".bin").mkdir(parents=True)
        (clone / "package.json").write_text("staged")
        git(clone, "add", "package.json")
        age_worktree(clone)
        git(clone, "commit", "-qm", "recent")
        commit = git(clone, "rev-parse", "HEAD")
        self.prune(linked=True)
        self.assertTrue(deps.exists())
        age_worktree(clone)
        self.prune(linked=True)
        self.assertFalse(deps.exists())
        self.assertEqual(git(clone, "rev-parse", "HEAD"), commit)

    def test_install_with_external_worktree_parent(self):
        home = self.root / "home"
        scratch = home / "scratch"
        scratch.mkdir(parents=True)
        parent = self.root / "External SSD/worktrees"
        parent.mkdir(parents=True)
        roots = [str(scratch), str(parent)]
        plist = subprocess.check_output([sys.executable, "-I", cleanup.__file__, "--install", *roots],
                                        env=dict(os.environ, HOME=str(home)), text=True)
        job = plistlib.loads(Path(plist.strip()).read_bytes())
        self.assertEqual(job["WatchPaths"], roots)
        self.assertEqual(job["ProgramArguments"][-3:], ["--apply", *roots])

    def test_agent_runs_on_directory_changes_without_a_timer(self):
        job = cleanup.job(self.root / "cleanup.py", self.root, [])
        self.assertEqual(job["WatchPaths"], [str(self.root)])
        self.assertTrue(job["RunAtLoad"])
        self.assertFalse({"StartInterval", "StartCalendarInterval", "KeepAlive"} & job.keys())
        self.assertIn("--apply", job["ProgramArguments"])
        plistlib.dumps(job)


if __name__ == "__main__":
    unittest.main()
