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


def git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)


def out(repo: str, *args: str) -> str:
    r = git(repo, *args)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def records(body: str) -> list[str]:
    return re.findall(r"^Clean head:[ \t]*(.*?)[ \t]*$", body.replace("\r", ""), re.M)


def trace(repo: str, commit: str, clean: set[str], base: str, depth: int = 20) -> str | None:
    """Returns None when commit is a clean head or plain merges of base onto one, else why not."""
    if commit in clean:
        return None
    parents = out(repo, "rev-list", "--parents", "-n", "1", commit).split()[1:]
    if len(parents) != 2 or depth == 0:
        return f"{commit[:12]} has no review: Clean head names {', '.join(c[:12] for c in sorted(clean))}"
    reason = f"merge {commit[:12]} brings in commits that are not on {base}"
    for side, upstream in (parents, parents[::-1]):
        if git(repo, "merge-base", "--is-ancestor", upstream, base).returncode:
            continue
        below = trace(repo, side, clean, base, depth - 1)
        if below:
            reason = below
            continue
        # A plain merge has exactly the tree git computes; a conflict or any hand edit does not.
        merged = git(repo, "merge-tree", "--write-tree", side, upstream)
        if merged.returncode == 1:
            return f"merge {commit[:12]} resolved conflicts with {base}; the resolution needs a review"
        if merged.returncode:
            raise RuntimeError(f"git merge-tree: {merged.stderr.strip()}")
        if merged.stdout.split()[0] != out(repo, "rev-parse", f"{commit}^{{tree}}"):
            return f"merge {commit[:12]} changed code beyond a plain merge of {base} into {side[:12]}"
        return None
    return reason


def check(body: str, head: str, base: str, head_ref: str, repo: str = ".") -> tuple[bool, str]:
    if head_ref.startswith(SYNC_BRANCH):
        files = out(repo, "diff", "--name-only", f"{base}...{head}").split("\n")
        if all(f.rsplit("/", 1)[-1] == "AGENTS.md" for f in files):
            return True, "rules-block sync PR that changes only AGENTS.md files"
    values = records(body)
    if f"owner-accepted {head}" in values:
        return True, f"the owner accepted {head[:12]}"
    clean = {v for v in values if SHA.fullmatch(v)}
    if head in clean:
        return True, f"review recorded for {head[:12]}"
    if not values:
        return False, "no `Clean head:` line in the PR body; converge-pr writes it when a review ends ready"
    if not clean:
        return False, f"no reviewed head recorded (Clean head: {values[-1]}); run converge-pr"
    reason = trace(repo, head, clean, base)
    return (True, f"{head[:12]} is a plain merge of {base} into a reviewed head") if reason is None else (False, reason)


def main() -> None:
    env = os.environ
    ok, reason = check(env.get("BODY", ""), env["HEAD"], env["BASE"], env.get("HEAD_REF", ""))
    print(f"Review record: {reason}" if ok else f"::error title=Review record::{reason}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
