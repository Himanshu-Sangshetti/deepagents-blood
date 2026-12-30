#!/usr/bin/env python3
"""Compare the Blood glob matcher with wcmatch, its upstream reference, on random patterns.

    fuzz_glob.py [--patterns N] [--seed N]     (needs the conformance venv)
"""

import argparse
import json
import random
import subprocess
import sys
from pathlib import Path

from deepagents.backends.utils import InvalidGlobPatternError, compile_grep_include_glob

REPO = Path(__file__).resolve().parents[1]
PIECES = [
    "a", "b", ".", "/", "/", "*", "**", "**/", "/**", "?", "[ab]", "[!a]", "[^.]", "[a-c]", "[.]", "[]a]", "[",
    "]", "{a,b}", "{a,.b}", "{,a}", "{1..3}", "{b..a}", "{", "}", ",", "\\*", "\\", "[[:alpha:]]", "[a/b]", "é", "!",
    "{a,{b,.a}/}", "01", "{01..03}", "-", "$", "${a,b}",
]  # fmt: skip
NAMES = ["a", "b", ".a", ".b", "ab", "a.b", "*", "é", "1", "2", "01", "[", "a]", "{a", "ba", "!a", "-", "$a"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--patterns", type=int, default=5000)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    cases = []
    for _ in range(args.patterns):
        pattern = "".join(rng.choices(PIECES, k=rng.randint(1, 6)))
        paths = ["/".join(rng.choices(NAMES, k=rng.randint(1, 4))) for _ in range(20)]
        try:
            matcher = compile_grep_include_glob(pattern)
            want = {"result": [matcher(p) for p in paths]}
        except InvalidGlobPatternError as exc:
            want = {"error": {"type": "InvalidGlobPatternError", "message": str(exc)}}
        cases.append((pattern, paths, want))
    requests = "".join(
        json.dumps({"method": "backends.utils.glob_match", "params": {"pattern": pattern, "paths": paths}}) + "\n"
        for pattern, paths, _ in cases
    )
    out = subprocess.run([str(REPO / "deepagents"), "rpc"], input=requests, capture_output=True, text=True, check=True)
    bad = 0
    for (pattern, paths, want), line in zip(cases, out.stdout.splitlines(), strict=True):
        got = json.loads(line)
        if got == want:
            continue
        bad += 1
        if bad <= 10:
            differ = [p for p, w, g in zip(paths, want.get("result", []), got.get("result", []), strict=False) if w != g]
            print(f"{pattern!r}: differs on {differ or [want, got]}")
    print(f"{len(cases) - bad} of {len(cases)} patterns agree")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
