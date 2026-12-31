#!/usr/bin/env python3
"""Compare the Blood glob matcher with wcmatch, its upstream reference, on random patterns.

The patterns are include globs, the patterns of permission rules, which also match hidden names, and bracket expressions
and braces put together from fragments, as either kind.

    fuzz_glob.py [--patterns N] [--seed N]     (needs the conformance venv)
"""

import argparse
import json
import logging
import random
import re
import subprocess
import sys
from pathlib import Path

import bracex
from deepagents.backends.utils import InvalidGlobPatternError, compile_grep_include_glob
from deepagents.middleware.filesystem import FilesystemPermission, _filter_paths_by_permission

REPO = Path(__file__).resolve().parents[1]
PIECES = [
    "a", "b", ".", "/", "/", "*", "**", "**/", "/**", "?", "[ab]", "[!a]", "[^.]", "[a-c]", "[.]", "[]a]", "[",
    "]", "{a,b}", "{a,.b}", "{,a}", "{1..3}", "{b..a}", "{", "}", ",", "\\*", "\\", "[[:alpha:]]", "[a/b]", "é", "!",
    "{a,{b,.a}/}", "01", "{01..03}", "-", "$", "${a,b}",
]  # fmt: skip
NAMES = ["a", "b", ".a", ".b", "ab", "a.b", "*", "é", "1", "2", "01", "[", "a]", "{a", "ba", "!a", "-", "$a"]
BRACKET_NAMES = [*"abczABZ019é.-^![]\\:~&| ", ".a", "a]", "-]", "[a", "b]", "^]"]


PERMISSION_PIECES = [*PIECES, "/**/", "\\/", "***", "..", "{a/**/,b}", "{a,b\\/}", "\\{a,b}"]
BRACKET_PIECES = [
    "[", "[", "]", "[:", ":]", "[:alpha:]", "[:digit:]", "[:lower:]", "[:space:]", "[:nope:]", "alpha", "-", "-", "-", "^", "!",
    "\\", "\\-", "\\]", "\\a", "\\.", "/", ".", "~", "&", "|", "a", "b", "z", "A", "0", "9", "é", "b-a", "z-a^", "a-c", "c-a-", "!-~",
]  # fmt: skip
BRACE_PIECES = [
    "{", "{", "{", "}", "}", "}", ",", ",", "..", ".", "$", "${", "\\", "\\{", "\\}", "\\,", "a", "b", "z", "A", "1", "3", "01", "-1", "+2", "é",
    "{}", "{a}", "{,}", "{1..3}", "{a..c}", "{1..a}", "{a..b..2}", "{0..2..+2}", "{A..z}", "/", "**", "[", "]",
]  # fmt: skip
PERMISSION_NAMES = [*NAMES, ".", "..", "...", "..a", "", ".\n", "..\n", "a\n"]

# wcmatch drops the opening bracket of these and matches what is left as a regular expression.
REFUSED = "a bracket pattern with a backwards range after a backwards range is not ported to Blood"

Case = tuple[str, list[str], dict, dict]


def some_paths(rng: random.Random, names: list[str], least: int) -> list[str]:
    return ["/".join(rng.choices(names, k=rng.randint(least, 4))) for _ in range(20)]


def spelled(rng: random.Random, pattern: str) -> str:
    """One of the pattern's expansions with the escapes gone, or some of its letters: random names never match one."""
    try:
        options = bracex.expand(pattern, keep_escapes=False, return_empty=True, limit=1000)
    except bracex.ExpansionLimitException:
        options = [pattern]
    return rng.choice(options) if rng.random() < 0.7 else "".join(rng.choices(pattern, k=rng.randint(1, 5)))


def without_position(error: re.error) -> str:
    """`re` counts positions in the expression wcmatch wrote, which Blood does not have."""
    return error.msg


def include_case(pattern: str, paths: list[str]) -> Case:
    try:
        matcher = compile_grep_include_glob(pattern)
        want = {"result": [matcher(p) for p in paths]}
    except InvalidGlobPatternError as exc:
        why = exc.__cause__
        message = f"Invalid glob pattern {pattern!r}: {without_position(why)}" if isinstance(why, re.error) else str(exc)
        want = {"error": {"type": "InvalidGlobPatternError", "message": message}}
    return pattern, paths, {"method": "backends.utils.glob_match", "params": {"pattern": pattern, "paths": paths}}, want


def permission_case(pattern: str, paths: list[str]) -> Case:
    """A deny rule, and which paths it leaves."""
    pattern = f"/{pattern}"
    paths = [f"/{path}" for path in paths]
    rule = {"operations": ["read"], "paths": [pattern], "mode": "deny"}
    try:
        permission = FilesystemPermission(**rule)
    except (ValueError, NotImplementedError) as exc:
        want = {"error": {"type": type(exc).__name__, "message": str(exc)}}
        return pattern, paths, {"method": "middleware.permissions.check_rule", "params": rule}, want
    try:
        want = {"result": _filter_paths_by_permission([permission], "read", paths)}
    except re.error as exc:
        want = {"error": {"type": "error", "message": without_position(exc)}}
    except (ValueError, IndexError) as exc:
        want = {"error": {"type": type(exc).__name__, "message": str(exc)}}
    params = {"rules": [rule], "operation": "read", "items": paths}
    return pattern, paths, {"method": "middleware.permissions.filter", "params": params}, want


def random_cases(rng: random.Random) -> list[Case]:
    include = "".join(rng.choices(PIECES, k=rng.randint(1, 6)))
    permission = "".join(rng.choices(PERMISSION_PIECES, k=rng.randint(1, 6)))
    bracket = f"{rng.choice(['', '', 'a', '**/'])}[{''.join(rng.choices(BRACKET_PIECES, k=rng.randint(1, 9)))}{rng.choice([']', ']', ']*', ''])}"
    braces = "".join(rng.choices(BRACE_PIECES, k=rng.randint(2, 10)))
    make, make_braces = rng.choice([include_case, permission_case]), rng.choice([include_case, permission_case])
    return [
        include_case(include, some_paths(rng, NAMES, 1)),
        permission_case(permission, some_paths(rng, PERMISSION_NAMES, 0)),
        make(bracket, rng.sample(BRACKET_NAMES, 20)),
        make_braces(braces, [spelled(rng, braces) for _ in range(20)]),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--patterns", type=int, default=5000, help="of each kind")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    logging.disable()  # upstream logs every pattern it refuses
    rng = random.Random(args.seed)
    cases = [case for _ in range(args.patterns) for case in random_cases(rng)]
    requests = "".join(json.dumps(request) + "\n" for _, _, request, _ in cases)
    out = subprocess.run([str(REPO / "deepagents"), "rpc"], input=requests, capture_output=True, text=True, check=True)
    bad = refused = 0
    for (pattern, paths, _, want), line in zip(cases, out.stdout.splitlines(), strict=True):
        got = json.loads(line)
        if got == want:
            continue
        if REFUSED in got.get("error", {}).get("message", ""):
            refused += 1
            continue
        bad += 1
        if bad <= 10:
            print(f"{pattern!r} on {paths}:\n  want {want}\n  got  {got}")
    print(f"{len(cases) - bad - refused} of {len(cases)} patterns agree; Blood refuses {refused} on purpose")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
