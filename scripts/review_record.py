#!/usr/bin/env python3
"""Pass a PR only when its body records a review of its current head.

Use a local clone or --remote URL. BASE lists the remote branches a merged-in commit must already be on.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile


SHA = re.compile(r"[0-9a-f]{40}")


def git(repo: str, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if r.returncode not in ok:
        print(f"::error title=Review record::git {' '.join(args)}: {' '.join(r.stderr.split())}")
        sys.exit(1)
    return r


def trace(repo: str, commit: str, clean: dict[str, str | None], bases: list[str]) -> str | None:
    """Returns None when commit is a clean head with only plain merges of commits on every base on top, else why not."""
    head = commit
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
        def fork(revision: str) -> list[str]:
            return git(repo, "merge-base", "--all", revision, bases[-1], ok=(0, 1)).stdout.split()

        if fork(commit) != [reviewed] or (head != commit and len(fork(head)) != 1):
            return "the PR target does not share the unique reviewed merge base"
    return None


def check(body: str, head: str, bases: list[str], repo: str = ".", *, remote: str | None = None) -> tuple[bool, str]:
    values = re.findall(r"^Clean head:[ \t]*(.*?)[ \t]*$", body.replace("\r", ""), re.M)
    if f"owner-accepted {head}" in values:
        return True, f"the owner accepted {head[:12]}"
    clean = {}
    for value in values:
        commit, _, fork = value.partition(" from ")
        if SHA.fullmatch(value):
            clean.setdefault(value, None)  # older writers recorded only the head
        elif SHA.fullmatch(commit) and SHA.fullmatch(fork):
            clean[commit] = fork
    if not clean:
        return False, "no reviewed head in a `Clean head:` line of the PR body; run converge-pr"
    if remote and (head not in clean or clean[head]):
        # Only merge verification needs file contents, which Git can fetch on demand.
        with tempfile.TemporaryDirectory() as history:
            git(history, "init", "-q")
            git(history, "remote", "add", "origin", remote)
            needed = bases[-1:] if head in clean else bases
            branches = [re.sub(r"^refs/(?:heads|remotes/origin)/", "", b) for b in needed]
            refs = [f"refs/heads/{b}:refs/remotes/origin/{b}" for b in dict.fromkeys(branches)]
            git(history, "fetch", "--no-tags", "--filter=blob:none", "origin", head, *refs)
            if head not in clean:
                # Older Git reads merge attributes only from the working tree.
                git(history, "sparse-checkout", "set", "--no-cone", ".gitattributes", "!**/.gitattributes/")
                git(history, "read-tree", "-mu", head)
            reason = trace(history, head, clean, [f"refs/remotes/origin/{b}" for b in branches])
    else:
        reason = trace(repo, head, clean, bases)
    return (True, f"review covers {head[:12]}") if reason is None else (False, reason)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--remote")
    args = parser.parse_args()
    env = os.environ
    ok, reason = check(env.get("BODY", ""), env["HEAD"], env["BASE"].split(), remote=args.remote)
    print(f"Review record: {reason}" if ok else f"::error title=Review record::{reason}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
