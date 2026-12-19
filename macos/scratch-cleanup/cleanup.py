"""Reclaim generated JS files from idle agent sandboxes on macOS."""
import argparse
import ctypes as ct
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import unquote_to_bytes

LABEL = "local.agent-scratch-cleanup"


@contextmanager
def changes(task):
    """Watch only during validation. Wait for a marker so queued writes arrive before deletion."""
    fs = ct.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    dispatch = ct.CDLL(None)
    ptr = ct.c_void_p
    for f in (fs.CFStringCreateWithFileSystemRepresentation, fs.CFArrayCreate,
              fs.FSEventStreamCreate, dispatch.dispatch_queue_create):
        f.restype = ptr
    fs.FSEventStreamCreate.argtypes = [ptr, ptr, ptr, ptr, ct.c_uint64, ct.c_double, ct.c_uint32]
    fs.FSEventStreamStart.restype = ct.c_bool
    delivered = threading.Event()
    changed = False

    @ct.CFUNCTYPE(None, ptr, ptr, ct.c_size_t, ct.POINTER(ct.c_char_p), ct.POINTER(ct.c_uint32), ptr)
    def record(stream, info, count, paths, flags, ids):
        nonlocal changed
        seen = False
        for i in range(count):
            if paths[i] not in (marker, temp) or flags[i] & 0x7:  # MustScanSubDirs or dropped events
                changed = True
            if paths[i] == marker:
                seen = True
        if seen:
            delivered.set()

    with ExitStack() as release:
        def own(handle, free):
            if not handle:
                raise OSError("Could not initialize workspace monitoring")
            release.callback(free, ptr(handle))
            return ptr(handle)

        scratch = Path(tempfile.mkdtemp()).resolve()
        release.callback(scratch.rmdir)
        release.callback((scratch / "check").unlink, missing_ok=True)
        temp = bytes(scratch)
        marker = bytes(scratch / "check")
        names = (ptr * 2)(*(own(fs.CFStringCreateWithFileSystemRepresentation(None, bytes(p)), fs.CFRelease)
                            for p in (task, scratch)))
        paths = own(fs.CFArrayCreate(None, names, 2, None), fs.CFRelease)
        queue = own(dispatch.dispatch_queue_create(b"scratch-cleanup", None), dispatch.dispatch_release)
        # SinceNow, NoDefer and FileEvents.
        stream = own(fs.FSEventStreamCreate(None, record, None, paths, ct.c_uint64(-1),
                                            0.01, 0x14), fs.FSEventStreamRelease)
        fs.FSEventStreamSetDispatchQueue(stream, queue)
        # Drain callbacks before Python releases the function pointer.
        drain = ct.CFUNCTYPE(None, ptr)(lambda _: None)
        release.callback(dispatch.dispatch_sync_f, queue, None, drain)
        release.callback(fs.FSEventStreamInvalidate, stream)
        if not fs.FSEventStreamStart(stream):
            raise OSError("Could not start workspace monitoring")
        release.callback(fs.FSEventStreamStop, stream)

        def modified():
            if changed:
                return True
            (scratch / "check").touch()
            if not delivered.wait(2):
                raise OSError("Missing filesystem event confirmation")
            fs.FSEventStreamFlushSync(stream)
            return changed

        yield modified


def file_stamp(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns


def old_tree(path, cutoff, device, target_inodes, snapshot=None, exclude=None, removed_from=None, generated=False):
    if path == exclude:
        return True
    info = path.lstat()
    directory = stat.S_ISDIR(info.st_mode)
    if info.st_dev != device or info.st_uid != os.getuid():
        return False
    removal_stamp = removed_from.get(info.st_ino) if directory and removed_from else None
    if info.st_mtime >= cutoff and info.st_mtime_ns != removal_stamp:
        return False
    if generated:
        if path.name.casefold() == ".git":
            return False
        # Bare repositories have no .git entry.
        if path.name.casefold() == "head" and (path.parent / "objects").is_dir():
            return False
    children = {} if snapshot is not None and directory else None
    if snapshot is not None:
        snapshot[path.name] = (file_stamp(info), children)
    if not directory:
        return True
    generated = generated or info.st_ino in target_inodes
    with os.scandir(path) as entries:
        return all(old_tree(Path(e.path), cutoff, device, target_inodes, children, exclude, removed_from, generated)
                   for e in entries)


def folded(path):
    return unicodedata.normalize("NFD", os.fsdecode(path)).casefold().rstrip("/") + "/"


def node_options(value):
    # Node splits on spaces. Backslash escapes the next character only inside double quotes.
    word = bytearray()
    quoted = False
    chars = iter(value)
    for char in chars:
        if char == ord('"'):
            quoted = not quoted
        elif quoted and char == ord("\\"):
            word.append(next(chars, char))
        elif not quoted and char == ord(" "):
            if word:
                yield bytes(word)
                word.clear()
        else:
            word.append(char)
    if word:
        yield bytes(word)


def script_paths(cwds):
    # Darwin KERN_PROCARGS2 preserves spaces that ps flattens between arguments.
    sysctl = ct.CDLL(None).sysctl
    buffer = ct.create_string_buffer(os.sysconf("SC_ARG_MAX"))
    for pid, cwd in cwds.items():
        mib = (ct.c_int * 3)(1, 49, pid)
        size = ct.c_size_t(len(buffer))
        if sysctl(mib, 3, buffer, ct.byref(size), None, 0):
            continue
        argc = ct.c_int.from_buffer(buffer).value
        # The executable path and NUL padding precede argv.
        args = buffer[ct.sizeof(ct.c_int):size.value].partition(b"\0")[2].lstrip(b"\0")
        argv = args.split(b"\0", argc)
        if len(argv) > argc:
            for entry in argv.pop().split(b"\0"):
                if entry.startswith(b"NODE_OPTIONS="):
                    argv.extend(node_options(entry.partition(b"=")[2]))
        for arg in argv:
            if arg.startswith((b"--require=", b"--import=", b"--preload=",
                               b"--loader=", b"--experimental-loader=")):
                arg = arg.partition(b"=")[2]
            local = re.match(rb"file:(?://(?:localhost)?)?(/(?!/)[^?#]*)", arg, re.I)
            if local:
                path = unquote_to_bytes(local[1])
                if b"\0" not in path:
                    yield path
                continue
            if arg and not arg.startswith(b"-"):
                yield os.path.join(cwd, arg)


def busy(task):
    uid = str(os.getuid())
    output = subprocess.check_output(["/usr/sbin/lsof", "-nP", "-u", uid, "-F0fn"])
    # Even NUL-delimited names can contain escaped bytes and doubled backslashes.
    output = re.sub(rb"\\\\|\\x([0-9a-fA-F]{2})",
                    lambda m: bytes.fromhex(m[1].decode()) if m[1] else b"\\", output)
    prefix = folded(task)
    cwds = {}
    # FSEvents holds the watched directory open in this process.
    for process in output.split(b"\0\np"):
        pid = int(process.lstrip(b"p").partition(b"\0")[0])
        cwd = re.search(rb"\nfcwd\0n(/[^\0]*)", process)
        if cwd:
            cwds[pid] = cwd[1]
        for name in process.split(b"\0"):
            if name.startswith(b"n/"):
                path = folded(name[1:])
                if path.startswith(prefix) and not (pid == os.getpid() and path == prefix):
                    return True
    # Servers launched elsewhere can close their entry script after startup.
    commands = subprocess.check_output(["/bin/ps", "-ww", "-U", uid, "-o", "args="],
                                       env=dict(os.environ, LC_ALL="en_US.UTF-8"))
    if prefix in folded(commands):
        return True
    paths = {arg for arg in commands.split() if arg.startswith(b"/")}
    paths.update(script_paths(cwds))
    return any(folded(os.path.realpath(path)).startswith(prefix) for path in paths)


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
    bun = (project / "bun.lock").is_file() or (project / "bun.lockb").is_file()
    locks = ("pnpm-lock.yaml", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock")
    if not bun and not any((project / lock).is_file() for lock in locks):
        return []
    if (project / ".keep").exists():
        return []
    candidates = [base / name for base in (project, *project.glob("apps/*"))
                  for name in ("node_modules", ".next")]
    paths = []
    for path in candidates:
        if not path.is_dir() or path.resolve() != path:
            continue
        if nested_checkout(project, path) or os.path.lexists(path.parent / ".keep"):
            continue
        if path.name == "node_modules":
            markers = (".modules.yaml", ".package-lock.json", ".yarn-integrity", ".yarn-state.yml", ".bin")
        else:
            markers = ("build-manifest.json", "dev/build-manifest.json")
        if any((path / marker).exists() for marker in markers):
            paths.append(path)
        # An app without executables may have only links into the selected pnpm store.
        elif (path.name == "node_modules" and project / "node_modules" in paths
              and (project / "pnpm-lock.yaml").is_file()
              and any(link.is_symlink() and link.resolve().is_relative_to(project / "node_modules/.pnpm")
                      and (link / "package.json").is_file()
                      for pattern in ("[!.@]*", "@*/*") for link in path.glob(pattern))):
            paths.append(path)
        elif bun and path.name == "node_modules":
            # Isolated Bun installs link packages from the store. Check real manifests in either layout.
            if any(p.is_file() and p.resolve() == p
                   for prefix in ("", ".bun/*/node_modules/")
                   for pattern in ("[!.@]*/package.json", "@*/*/package.json")
                   for p in path.glob(prefix + pattern)):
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
    # Git's icase pathspec can miss Unicode case changes on APFS.
    return not dirty(repo) and clean_index(repo, folded(path.relative_to(repo)))


def clean_index(repo, prefix=None):
    for entry in git(repo, "ls-files", "--stage", "-v", "-z").split(b"\0"):
        fields, _, name = entry.partition(b"\t")
        if fields[:1].islower() or (prefix and folded(name).startswith(prefix)):
            return False
        # Sparse checkout omits files. A present skip-worktree file can hide local edits.
        if fields.startswith(b"S ") and os.path.lexists(repo / os.fsdecode(name)):
            return False
        # --recurse-submodules drops flags on the gitlink itself.
        if fields[2:8] == b"160000":
            submodule = repo / os.fsdecode(name)
            if os.path.lexists(submodule / ".git") and not clean_index(submodule):
                return False
    return True


def directory_entries(parent, exclude=None):
    with os.scandir(parent) as entries:
        return {e.name: e.inode() for e in entries if e.inode() != exclude}


def remove_generated(path, expected, pins):
    # Only visit names from the final scan. An installer can reuse the same directory.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def remove(parent, name, entry):
        checked, children = entry
        if children is None:
            if any(map(os.path.lexists, pins)) or file_stamp(os.lstat(name, dir_fd=parent)) != checked:
                return False
            os.unlink(name, dir_fd=parent)
            return True

        target = os.open(name, flags, dir_fd=parent)
        try:
            opened = os.fstat(target)
            if file_stamp(opened) != checked:
                return False
            for child, item in children.items():
                if not remove(target, child, item):
                    return False
            if any(map(os.path.lexists, pins)) or not os.path.samestat(opened, os.lstat(name, dir_fd=parent)):
                return False
            os.rmdir(name, dir_fd=parent)
            return True
        finally:
            os.close(target)

    parent = os.open(path.parent, flags)
    try:
        return remove(parent, path.name, expected)
    finally:
        os.close(parent)


def prune(root, linked, apply, worktree_parents=()):
    try:
        resolved = root.resolve()
        if resolved != Path(os.path.abspath(root)) or not root.is_dir():
            return
        device = resolved.stat().st_dev
        reserved = [folded(p.resolve()) for p in worktree_parents]
        tasks = sorted(resolved.iterdir())
    except (OSError, RuntimeError) as error:
        print("Skipped", root, error, file=sys.stderr)
        return
    now = time.time()
    scratch_cutoff = now - 3 * 86400
    worktree_cutoff = now - 7 * 86400
    for task in tasks:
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
            removed_from = {}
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
                    with changes(task) as modified:
                        admins = {}
                        if not clean(task if linked else project, path, linked, cutoff, admins):
                            continue
                        if any(dirty(repo) for repo in admins):
                            continue
                        if not old_tree(path, cutoff, device, target_inodes):
                            break
                        if not old_tree(task, task_cutoff, device, target_inodes, None, path, removed_from):
                            break
                        snapshot = {} if apply else None
                        if not old_tree(path, cutoff, device, target_inodes, snapshot):
                            break
                        siblings = directory_entries(path.parent, targets[path].st_ino)
                        if any(dirty(repo) for repo in admins) or busy(task) or modified():
                            break
                        # Git replaces the index and creates worktree locks in the admin directory.
                        if any(admin.stat().st_mtime_ns != stamp or (admin / "index.lock").exists()
                               or (admin / "locked").exists() for admin, stamp in admins.values()):
                            continue
                        pins = {p / ".keep" for p in (task, project, path.parent)}
                        if any(map(os.path.lexists, pins)):
                            break
                        current = path.lstat()
                        if path.resolve() != path or not os.path.samestat(targets[path], current) or current.st_mtime >= cutoff:
                            break
                    if apply:
                        if snapshot[path.name][0] != file_stamp(current):
                            break
                        if not remove_generated(path, snapshot.pop(path.name), pins):
                            break
                        # Accept only the parent's exact timestamp after our removal.
                        parent = path.parent.stat()
                        if directory_entries(path.parent) == siblings:
                            removed_from[parent.st_ino] = parent.st_mtime_ns
                    print("Removed" if apply else "Would remove", path, flush=True)
        except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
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
