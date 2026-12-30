#!/usr/bin/env python3
"""Compare the Blood glob matcher with wcmatch, its upstream reference, on random patterns.

Half of them are include globs, half are the patterns of permission rules, which also match hidden names.

    fuzz_glob.py [--patterns N] [--seed N]     (needs the conformance venv)
"""

import argparse
import json
import random
import subprocess
import sys
from pathlib import Path

from deepagents.backends.utils import InvalidGlobPatternError, compile_grep_include_glob
from deepagents.middleware.filesystem import FilesystemPermission, _filter_paths_by_permission

REPO = Path(__file__).resolve().parents[1]
PIECES = [
    "a", "b", ".", "/", "/", "*", "**", "**/", "/**", "?", "[ab]", "[!a]", "[^.]", "[a-c]", "[.]", "[]a]", "[",
    "]", "{a,b}", "{a,.b}", "{,a}", "{1..3}", "{b..a}", "{", "}", ",", "\\*", "\\", "[[:alpha:]]", "[a/b]", "é", "!",
    "{a,{b,.a}/}", "01", "{01..03}", "-", "$", "${a,b}",
]  # fmt: skip
NAMES = ["a", "b", ".a", ".b", "ab", "a.b", "*", "é", "1", "2", "01", "[", "a]", "{a", "ba", "!a", "-", "$a"]


PERMISSION_PIECES = [*PIECES, "/**/", "\\/", "***", "..", "{a/**/,b}", "{a,b\\/}", "\\{a,b}"]
PERMISSION_NAMES = [*NAMES, ".", "..", "...", "..a", ""]

Case = tuple[str, list[str], dict, dict]


def include_case(rng: random.Random) -> Case:
    pattern = "".join(rng.choices(PIECES, k=rng.randint(1, 6)))
    paths = ["/".join(rng.choices(NAMES, k=rng.randint(1, 4))) for _ in range(20)]
    try:
        matcher = compile_grep_include_glob(pattern)
        want = {"result": [matcher(p) for p in paths]}
    except InvalidGlobPatternError as exc:
        want = {"error": {"type": "InvalidGlobPatternError", "message": str(exc)}}
    return pattern, paths, {"method": "backends.utils.glob_match", "params": {"pattern": pattern, "paths": paths}}, want


def permission_case(rng: random.Random) -> Case:
    """A deny rule, and which paths it leaves."""
    pattern = "/" + "".join(rng.choices(PERMISSION_PIECES, k=rng.randint(1, 6)))
    paths = ["/" + "/".join(rng.choices(PERMISSION_NAMES, k=rng.randint(0, 4))) for _ in range(20)]
    rule = {"operations": ["read"], "paths": [pattern], "mode": "deny"}
    try:
        want = {"result": _filter_paths_by_permission([FilesystemPermission(**rule)], "read", paths)}
    except ValueError as exc:
        want = {"error": {"type": "ValueError", "message": str(exc)}}
    if "error" in want and "expansion limit" not in want["error"]["message"]:
        return pattern, paths, {"method": "middleware.permissions.check_rule", "params": rule}, want
    params = {"rules": [rule], "operation": "read", "items": paths}
    return pattern, paths, {"method": "middleware.permissions.filter", "params": params}, want


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--patterns", type=int, default=5000, help="of each kind")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    cases = [make(rng) for make in (include_case, permission_case) for _ in range(args.patterns)]
    requests = "".join(json.dumps(request) + "\n" for _, _, request, _ in cases)
    out = subprocess.run([str(REPO / "deepagents"), "rpc"], input=requests, capture_output=True, text=True, check=True)
    bad = 0
    for (pattern, paths, _, want), line in zip(cases, out.stdout.splitlines(), strict=True):
        got = json.loads(line)
        if got == want:
            continue
        bad += 1
        if bad <= 10:
            print(f"{pattern!r} on {paths}:\n  want {want}\n  got  {got}")
    print(f"{len(cases) - bad} of {len(cases)} patterns agree")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
