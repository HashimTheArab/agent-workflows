#!/usr/bin/env python3
"""Pass a PR only when its body records a review of its current head.

Run in a full clone of the PR with BODY, HEAD (SHA), BASE (e.g. origin/main) and HEAD_REF set.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys


SHA = re.compile(r"[0-9a-f]{40}")
SYNC_BRANCH = "agents-block-sync/"  # branches the AGENTS block sync action opens


def git(repo: str, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if r.returncode not in ok:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r


def trace(repo: str, commit: str, clean: set[str], base: str) -> str | None:
    """Returns None when commit is a clean head with only plain merges of base on top, else why not."""
    while commit not in clean:
        parents = git(repo, "rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
        if len(parents) != 2:
            return f"{commit[:12]} has no review: Clean head names {', '.join(c[:12] for c in sorted(clean))}"
        side, upstream = parents  # CLI merges and GitHub's Update branch both put the PR branch first
        if git(repo, "merge-base", "--is-ancestor", upstream, base, ok=(0, 1)).returncode:
            return f"merge {commit[:12]} brings in commits that are not on {base}"
        # A plain merge has exactly the tree git computes; a conflict or any hand edit does not.
        merged = git(repo, "merge-tree", "--write-tree", side, upstream, ok=(0, 1))
        if merged.returncode:
            return f"merge {commit[:12]} resolved conflicts with {base}; the resolution needs a review"
        if merged.stdout.split()[0] != git(repo, "rev-parse", f"{commit}^{{tree}}").stdout.strip():
            return f"merge {commit[:12]} changed code beyond a plain merge of {base} into {side[:12]}"
        commit = side
    return None


def check(body: str, head: str, base: str, head_ref: str, repo: str = ".") -> tuple[bool, str]:
    if head_ref.startswith(SYNC_BRANCH):
        files = git(repo, "diff", "--name-only", f"{base}...{head}").stdout.splitlines()
        if all(f.rsplit("/", 1)[-1] == "AGENTS.md" for f in files):
            return True, "rules-block sync PR that changes only AGENTS.md files"
    values = re.findall(r"^Clean head:[ \t]*(.*?)[ \t]*$", body.replace("\r", ""), re.M)
    if f"owner-accepted {head}" in values:
        return True, f"the owner accepted {head[:12]}"
    clean = {v for v in values if SHA.fullmatch(v)}
    if not clean:
        return False, "no reviewed head in a `Clean head:` line of the PR body; run converge-pr"
    reason = trace(repo, head, clean, base)
    return (True, f"review covers {head[:12]}") if reason is None else (False, reason)


def main() -> None:
    env = os.environ
    ok, reason = check(env.get("BODY", ""), env["HEAD"], env["BASE"], env.get("HEAD_REF", ""))
    print(f"Review record: {reason}" if ok else f"::error title=Review record::{reason}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
