#!/usr/bin/env python3
"""Pass a PR only when its body records a review of its current head.

Run in a full clone of the PR with BODY, HEAD (SHA) and BASE set. BASE lists the refs, space-separated, that a
merged-in commit must already be on (e.g. "refs/remotes/origin/main").
"""

from __future__ import annotations

import os
import re
import subprocess
import sys


SHA = re.compile(r"[0-9a-f]{40}")


def git(repo: str, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if r.returncode not in ok:
        print(f"::error title=Review record::git {' '.join(args)}: {' '.join(r.stderr.split())}")
        sys.exit(1)
    return r


def trace(repo: str, commit: str, clean: dict[str, str | None], bases: list[str]) -> str | None:
    """Returns None when commit is a clean head with only plain merges of commits on every base on top, else why not."""
    base = " and ".join(bases)
    while commit not in clean:
        parents = git(repo, "rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
        if len(parents) != 2:
            return f"{commit[:12]} has no review: Clean head names {', '.join(c[:12] for c in sorted(clean))}"
        side, upstream = parents  # CLI merges and GitHub's Update branch both put the PR branch first
        if any(git(repo, "merge-base", "--is-ancestor", upstream, b, ok=(0, 1)).returncode for b in bases):
            return f"merge {commit[:12]} brings in commits that are not on {base}"
        # A plain merge has exactly the tree git computes; a conflict or any hand edit does not.
        merged = git(repo, "merge-tree", "--write-tree", side, upstream, ok=(0, 1))
        if merged.returncode:
            return f"merge {commit[:12]} resolved conflicts with {base}; the resolution needs a review"
        if merged.stdout.split()[0] != git(repo, "rev-parse", f"{commit}^{{tree}}").stdout.strip():
            return f"merge {commit[:12]} changed code beyond a plain merge of {base} into {side[:12]}"
        commit = side
    reviewed = clean[commit]
    if reviewed:
        # Ordinary target advances leave the reviewed diff unchanged. Retargeting can expose extra commits.
        def fork(base: str) -> list[str]:
            return git(repo, "merge-base", "--all", commit, base, ok=(0, 1)).stdout.split()

        previous = fork(reviewed)
        if len(previous) != 1 or previous != fork(bases[-1]):
            return "the PR target does not share the unique reviewed merge base"
    return None


def check(body: str, head: str, bases: list[str], repo: str = ".") -> tuple[bool, str]:
    lines = body.replace("\r", "").split("\n")
    if any(line.startswith("Clean head:") and line.removeprefix("Clean head:").strip() == f"owner-accepted {head}" for line in lines):
        return True, f"the owner accepted {head[:12]}"
    clean = {}
    for line, following in zip(lines, lines[1:] + [""]):
        if match := re.fullmatch(r"Clean head:[ \t]*([0-9a-f]{40})[ \t]*", line):
            commit = match[1]
            if following.startswith("Reviewed base:"):
                base = following.removeprefix("Reviewed base:").strip()
                if not SHA.fullmatch(base):
                    return False, "invalid reviewed base"
                clean[commit] = base
            else:
                clean.setdefault(commit, None)  # older writers recorded only the head
    if not clean:
        return False, "no reviewed head in a `Clean head:` line of the PR body; run converge-pr"
    reason = trace(repo, head, clean, bases)
    return (True, f"review covers {head[:12]}") if reason is None else (False, reason)


def main() -> None:
    env = os.environ
    ok, reason = check(env.get("BODY", ""), env["HEAD"], env["BASE"].split())
    print(f"Review record: {reason}" if ok else f"::error title=Review record::{reason}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
