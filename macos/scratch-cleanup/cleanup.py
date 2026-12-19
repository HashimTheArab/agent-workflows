"""Reclaim generated JS files from idle agent sandboxes on macOS."""
import argparse
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

LABEL = "local.agent-scratch-cleanup"


def old_tree(path, cutoff, device, target_inodes, generated=False, exclude=None, dir_cutoff=None):
    if path == exclude:
        return True
    info = path.lstat()
    directory = stat.S_ISDIR(info.st_mode)
    limit = dir_cutoff if directory and dir_cutoff is not None else cutoff
    if info.st_dev != device or info.st_uid != os.getuid() or info.st_mtime >= limit:
        return False
    if generated:
        if path.name.casefold() == ".git":
            return False
        # Bare repositories have no .git entry.
        if path.name.casefold() == "head" and (path.parent / "objects").is_dir():
            return False
    if not directory:
        return True
    generated = generated or info.st_ino in target_inodes
    with os.scandir(path) as entries:
        return all(old_tree(Path(e.path), cutoff, device, target_inodes, generated, exclude, dir_cutoff)
                   for e in entries)


def folded(path):
    return unicodedata.normalize("NFD", os.fsdecode(path)).casefold().rstrip("/") + "/"


def busy(task):
    uid = str(os.getuid())
    output = subprocess.check_output(["/usr/sbin/lsof", "-nP", "-u", uid, "-F0n"])
    # Even NUL-delimited names can contain escaped bytes and doubled backslashes.
    output = re.sub(rb"\\\\|\\x([0-9a-fA-F]{2})",
                    lambda m: bytes.fromhex(m[1].decode()) if m[1] else b"\\", output)
    prefix = folded(task)
    if any(folded(name[1:]).startswith(prefix)
           for name in output.split(b"\0") if name.startswith(b"n/")):
        return True
    # Servers launched elsewhere can close their entry script after startup.
    commands = subprocess.check_output(["/bin/ps", "-ww", "-U", uid, "-o", "args="],
                                       env=dict(os.environ, LC_ALL="en_US.UTF-8"))
    return prefix in folded(commands)


def nested_checkout(project, path):
    for parent in path.parents:
        if parent == project:
            return False
        if os.path.lexists(parent / ".git"):
            return True
    return True


def eligible(project):
    if project.resolve() != project or not (project / "package.json").is_file():
        return []
    locks = ("pnpm-lock.yaml", "package-lock.json", "npm-shrinkwrap.json", "bun.lock", "bun.lockb", "yarn.lock")
    if not any((project / lock).is_file() for lock in locks):
        return []
    if (project / ".keep").exists():
        return []
    candidates = [project / "node_modules", project / ".next", *project.glob("apps/*/.next")]
    paths = []
    for path in candidates:
        if not path.is_dir() or path.resolve() != path:
            continue
        if nested_checkout(project, path):
            continue
        if path.name == "node_modules":
            markers = (".modules.yaml", ".package-lock.json", ".yarn-integrity", ".yarn-state.yml", ".bin")
        else:
            markers = ("build-manifest.json", "dev/build-manifest.json")
        if any((path / marker).exists() for marker in markers):
            paths.append(path)
    return paths


def clean(project, path, linked, cutoff, admins):
    metadata = project / ".git"
    if nested_checkout(project, path) or (linked and not metadata.is_file()):
        return False
    repos = [p for p in (project, *project.parents) if os.path.lexists(p / ".git")]
    if any((p / ".git").is_symlink() for p in repos):
        return False
    return all(clean_checkout(repo, path, cutoff, admins) for repo in repos)


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.check_output(["/usr/bin/git", "--no-optional-locks", "-c",
                                    "core.fsmonitor=false", "-C", repo, *args], env=env)


def dirty(repo):
    return bool(git(repo, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"))


def clean_checkout(repo, path, cutoff, admins):
    admin = Path(os.fsdecode(git(repo, "rev-parse", "--absolute-git-dir")).removesuffix("\n"))
    admins[repo] = (admin, admin.stat().st_mtime_ns)
    if (repo / ".git").is_file():
        if (admin / "locked").exists() or not (admin / "commondir").exists():
            return False
        for record in (admin / "HEAD", admin / "logs/HEAD", admin / "COMMIT_EDITMSG"):
            if record.exists() and record.stat().st_mtime >= cutoff:
                return False
    if dirty(repo):
        return False

    # Git's icase pathspec can miss Unicode case changes on APFS.
    prefix = folded(path.relative_to(repo))
    tracked = git(repo, "ls-files", "-z")
    return not any(folded(name).startswith(prefix) for name in tracked.split(b"\0"))


def prune(root, linked, apply, worktree_parents=()):
    resolved = root.resolve()
    if resolved != Path(os.path.abspath(root)) or not root.is_dir():
        return
    now = time.time()
    scratch_cutoff = now - 3 * 86400
    worktree_cutoff = now - 7 * 86400
    device = resolved.stat().st_dev
    reserved = [folded(p.resolve()) for p in worktree_parents]
    for task in sorted(resolved.iterdir()):
        try:
            if not linked and not re.fullmatch(r"[\w-]+\.[A-Za-z0-9]{6,10}", task.name):
                continue
            if task.is_symlink() or not task.is_dir() or (task / ".keep").exists():
                continue
            if linked and not (task / ".git").is_file():
                continue
            if any(folded(task).startswith(p) or p.startswith(folded(task)) for p in reserved):
                continue
            in_worktree = linked or any((p / ".git").is_file() for p in (task, *task.parents))
            task_cutoff = worktree_cutoff if in_worktree else scratch_cutoff
            if task.stat().st_mtime >= task_cutoff:
                continue
            projects = [task]
            projects.extend(p for p in task.iterdir() if p.is_dir() and not p.name.startswith("."))
            groups = {p: eligible(p) for p in projects}
            targets = {p: p.stat() for paths in groups.values() for p in paths}
            target_inodes = {info.st_ino for info in targets.values()}
            if not targets or not old_tree(task, task_cutoff, device, target_inodes):
                continue
            dir_cutoff = task_cutoff
            for project, paths in groups.items():
                if not paths:
                    continue
                cutoff = task_cutoff
                if not in_worktree and (project / ".git").is_file():
                    cutoff = worktree_cutoff
                    if not old_tree(project, cutoff, device, target_inodes):
                        continue
                for path in paths:
                    if busy(task) or (task / ".keep").exists() or path.resolve() != path:
                        break
                    admins = {}
                    if not clean(task if linked else project, path, linked, cutoff, admins):
                        continue
                    if any(dirty(repo) for repo in admins):
                        continue
                    # Check both sides of the source walk for closed output writes.
                    if not old_tree(path, cutoff, device, target_inodes):
                        break
                    if not old_tree(task, task_cutoff, device, target_inodes, False, path, dir_cutoff):
                        break
                    if not old_tree(path, cutoff, device, target_inodes):
                        break
                    # A tracked source can change during the last output walk.
                    if any(dirty(repo) for repo in admins) or busy(task):
                        break
                    # Git replaces the index and creates worktree locks in the admin directory.
                    if any(admin.stat().st_mtime_ns != stamp or (admin / "index.lock").exists()
                           or (admin / "locked").exists() for admin, stamp in admins.values()):
                        continue
                    if os.path.lexists(task / ".keep") or os.path.lexists(project / ".keep"):
                        break
                    current = path.lstat()
                    if path.resolve() != path or not os.path.samestat(targets[path], current) or current.st_mtime >= cutoff:
                        break
                    if apply:
                        shutil.rmtree(path)
                        # Our removal changed the parent directory's mtime.
                        dir_cutoff = time.time()
                    print("Removed" if apply else "Would remove", path, flush=True)
        except (OSError, subprocess.CalledProcessError) as error:
            print("Skipped", task, error, file=sys.stderr)


def job(script, scratch, parents):
    roots = list(map(str, [scratch, *parents]))
    return dict(Label=LABEL, ProgramArguments=[sys.executable, "-I", str(script), "--apply", *roots],
                RunAtLoad=True, WatchPaths=roots, ProcessType="Background", LowPriorityIO=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--install", action="store_true")
    parser.add_argument("scratch", type=Path)
    parser.add_argument("worktree_parents", nargs="*", type=Path)
    args = parser.parse_args()
    if args.install:
        home = Path.home()
        script = home / ".local/share" / LABEL / "cleanup.py"
        plist = home / "Library/LaunchAgents" / (LABEL + ".plist")
        if home not in args.scratch.parents:
            parser.error(f"Expected a scratch directory below {home}: {args.scratch}")
        for root in [args.scratch, *args.worktree_parents]:
            if not root.is_dir() or root.resolve() != root or home.is_relative_to(root):
                parser.error(f"Expected an absolute directory that does not contain {home}: {root}")
        script.parent.mkdir(parents=True, exist_ok=True)
        plist.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(__file__, script)
        plist.write_bytes(plistlib.dumps(job(script, args.scratch, args.worktree_parents)))
        print(plist)
        return
    if not shutil.rmtree.avoids_symlink_attacks:
        parser.error("Requires symlink-safe directory removal")
    prune(args.scratch, False, args.apply, args.worktree_parents)
    for parent in args.worktree_parents:
        prune(parent, True, args.apply)


if __name__ == "__main__":
    main()
