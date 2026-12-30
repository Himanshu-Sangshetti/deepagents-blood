#!/usr/bin/env python3
"""The only writer to main.

    merge_queue.py BRANCH [BRANCH ...]     land up to 3 reviewed branches, in this order

Each branch is rebased onto the batch and the exact resulting commit is tested. If the batch fails, a binary search
finds the first bad branch. The branches before it land, it is bounced, and the rest are tried again without it.
main only ever fast-forwards to a commit that passed.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MAX_BATCH = 3


def git(*args: str, cwd: Path = REPO) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def stack(tree: Path, base: str, branches: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Rebase each branch onto the one before it. Returns (branch, tip) pairs and the branches that conflict."""
    tips, conflicts, tip = [], [], base
    for branch in branches:
        git("checkout", "-q", "--detach", f"origin/{branch}", cwd=tree)
        if subprocess.run(["git", "rebase", "-q", tip], cwd=tree, capture_output=True).returncode:
            git("rebase", "--abort", cwd=tree)
            conflicts.append(branch)
            continue
        tip = git("rev-parse", "HEAD", cwd=tree)
        tips.append((branch, tip))
    return tips, conflicts


def passes(tree: Path, base: str, sha: str) -> bool:
    git("checkout", "-q", "--detach", sha, cwd=tree)
    print(f"queue: testing {sha[:12]}", flush=True)
    lint = [sys.executable, "scripts/commit_lint.py", "--range", f"{base}..{sha}"]
    return all(subprocess.run(step, cwd=tree).returncode == 0 for step in (lint, ["scripts/check.sh"]))


def land(tree: Path, branches: list[str]) -> list[str]:
    """Land what passes; return the bounced branches."""
    bounced = []
    while branches:
        git("fetch", "-q", "origin", "main", *branches)
        base = git("rev-parse", "origin/main")
        tips, conflicts = stack(tree, base, branches)
        bounced += conflicts
        if not tips:
            break
        good, bad = -1, len(tips)
        if passes(tree, base, tips[-1][1]):
            good = len(tips) - 1
        else:
            bad = len(tips) - 1
            while bad - good > 1:
                middle = (good + bad) // 2
                if passes(tree, base, tips[middle][1]):
                    good = middle
                else:
                    bad = middle
        if good >= 0:
            # A plain push refuses anything but a fast-forward, so a moved main fails here instead of being overwritten.
            git("push", "-q", "origin", f"{tips[good][1]}:refs/heads/main")
            print(f"queue: main is now {tips[good][1][:12]}: {', '.join(name for name, _ in tips[: good + 1])}")
        if bad == len(tips):
            break
        bounced.append(tips[bad][0])
        branches = [name for name, _ in tips[bad + 1 :]]
    return bounced


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("branches", nargs="+")
    branches = parser.parse_args().branches
    if len(branches) > MAX_BATCH:
        sys.exit(f"queue: at most {MAX_BATCH} branches in a batch")
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp, "tree")
        git("worktree", "add", "-q", "--detach", str(tree))
        try:
            bounced = land(tree, branches)
        finally:
            git("worktree", "remove", "--force", str(tree))
    for branch in bounced:
        print(f"queue: bounced {branch}")
    return int(bool(bounced))


if __name__ == "__main__":
    sys.exit(main())
