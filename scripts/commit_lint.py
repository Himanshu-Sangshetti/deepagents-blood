#!/usr/bin/env python3
"""Enforce the commit rules in AGENTS.md.

    commit_lint.py --message FILE      lint one message (the commit-msg hook)
    commit_lint.py --range BASE..HEAD  lint every commit in a range (CI, merge queue)
"""

import argparse
import re
import subprocess
import sys

TYPES = ("feat", "fix", "perf", "refactor", "test", "bench", "ci", "docs", "chore", "revert")
SUBJECT = re.compile(rf"^({'|'.join(TYPES)})\([a-z0-9][a-z0-9_./-]*\)!?: \S.*[^.]$")
SCOREBOARD = "conformance/scoreboard.json"
PACKAGE_SCOREBOARD = re.compile(r"^libs/.+/conformance/scoreboard/.+\.json$")
SCOREBOARD_LINE = re.compile(r"^Scoreboard: \d+ -> \d+ of \d+", re.M)
MAX_SUBJECT = 72
MAX_CHANGED_LINES = 1500
MAX_FILE_BYTES = 512 * 1024
# The README's pictures, the only binaries a commit may carry. The size cap still applies.
PICTURES = re.compile(r"^docs/assets/[^/]+\.(png|gif)$")
# Lockfiles and data that a tool writes: exempt from the changed-lines cap only.
GENERATED = re.compile(r"(^|/)(package\.lock|[^/]+\.json)$")
JUNK = re.compile(r"(^|/)(__pycache__|\.venv|\.upstream|node_modules)/|\.(pyc|o|so|a|log|tmp)$|^deepagents$")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def lint_message(message: str) -> list[str]:
    lines = [line for line in message.splitlines() if not line.startswith("#")]
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ["empty message"]
    problems = []
    if not SUBJECT.match(lines[0]):
        problems.append(f"subject must be `type(scope): summary` with no final period; types: {', '.join(TYPES)}")
    if len(lines[0]) > MAX_SUBJECT:
        problems.append(f"subject is {len(lines[0])} characters; the limit is {MAX_SUBJECT}")
    if len(lines) < 3 or lines[1].strip() or not lines[2].strip():
        problems.append("needs a blank line, then a short body saying what and why")
    return problems


def lint_commit(sha: str) -> list[str]:
    problems = lint_message(git("log", "-1", "--format=%B", sha))
    if len(git("log", "-1", "--format=%P", sha).split()) > 1:
        return [*problems, "merge commits are not allowed; rebase instead"]
    changed = 0
    for row in git("show", "--numstat", "--no-renames", "--format=", sha).splitlines():
        added, removed, path = row.split("\t", 2)
        if added == "-":
            if not PICTURES.match(path):
                problems.append(f"binary file: {path}")
            continue
        if JUNK.search(path) and int(added):
            problems.append(f"generated file: {path}")
        if not GENERATED.search(path):
            changed += int(added) + int(removed)
        if (path == SCOREBOARD or PACKAGE_SCOREBOARD.match(path)) and not SCOREBOARD_LINE.search(git("log", "-1", "--format=%b", sha)):
            problems.append("changes the scoreboard but has no `Scoreboard: OLD -> NEW of TOTAL` line")
    for row in git("diff-tree", "-r", "--root", "--no-commit-id", "--diff-filter=AM", sha).splitlines():
        meta, path = row.split("\t", 1)
        if int(git("cat-file", "-s", meta.split()[3])) > MAX_FILE_BYTES:
            problems.append(f"file is larger than {MAX_FILE_BYTES // 1024} KiB: {path}")
    if changed > MAX_CHANGED_LINES:
        problems.append(f"changes {changed} hand-written lines; split it (limit {MAX_CHANGED_LINES})")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--message")
    group.add_argument("--range")
    args = parser.parse_args()
    if args.message:
        with open(args.message, encoding="utf-8") as handle:
            found = {"message": lint_message(handle.read())}
    else:
        shas = git("rev-list", "--reverse", args.range).split()
        found = {git("log", "-1", "--format=%h %s", sha).strip(): lint_commit(sha) for sha in shas}
    failed = False
    for name, problems in found.items():
        for problem in problems:
            failed = True
            print(f"commit-lint: {name}: {problem}", file=sys.stderr)
    if not failed and args.range:
        print(f"commit-lint: {len(found)} commit(s) ok")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
