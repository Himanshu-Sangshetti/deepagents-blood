#!/usr/bin/env python3
"""Run upstream's unit tests against Blood and keep the scoreboard.

    run.py                 run everything; fail if a test the scoreboard has as `pass` no longer passes
    run.py --record        same, then write new passes to scoreboard.json (never removes one)
    run.py PATH...         run some test files or ids, relative to tests/unit_tests; prints failures
    run.py --inventory     rebuild the list of tests from upstream itself (after moving the pin)
    run.py --summary       print the committed totals, and one line per test file

na.json lists the tests that can only test Python internals, each with the Blood tests or check scenarios that cover its
behaviour. The scoreboard has them as `na`. Every run fails if the two disagree, if a mapped test or scenario is gone,
or if such a test passes.

Run conformance/setup.sh and `blood build` first.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SUITE = REPO / ".upstream/suite/libs/deepagents"
SCOREBOARD = HERE / "scoreboard.json"
HOLLOW = HERE / "hollow.json"
NA = HERE / "na.json"
OUT = HERE / "out"

Board = dict[str, dict[str, str]]


def run_pytest(targets: list[str], *, upstream: bool = False, verbose: bool = False) -> dict[str, str]:
    """Statuses by test id, from upstream's own package or from the Blood shim."""
    OUT.mkdir(exist_ok=True)
    results = OUT / "results.json"
    results.unlink(missing_ok=True)
    package = REPO / ".upstream/repo/libs/deepagents" if upstream else HERE / "shim"
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(package), str(HERE)]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "CONFORMANCE_RESULTS": str(results),
        # Upstream skips its local shell tests unless asked; they need nothing but /bin/sh.
        "RUN_SANDBOX_TESTS": "true",
        # Never let a test reach a paid API, whatever the machine has configured.
        "OPENAI_API_KEY": "fake",
        "ANTHROPIC_API_KEY": "fake",
    }
    command = [
        *(str(REPO / ".venv/bin/python"), "-m", "pytest", "-p", "plugin", "-p", "no:cacheprovider"),
        *("-q", "--timeout=20", "--continue-on-collection-errors"),
        *(["--tb=short"] if verbose else ["--tb=no", "-n", os.environ.get("CONFORMANCE_JOBS", "auto")]),
        *(f"tests/unit_tests/{target}" for target in targets or [""]),
    ]
    with (OUT / "pytest.log").open("w") as log:
        subprocess.run(command, cwd=SUITE, env=env, stdout=None if verbose else log, stderr=subprocess.STDOUT, check=False)
    if not results.exists():
        sys.exit(f"conformance: pytest did not finish; see {OUT / 'pytest.log'}")
    statuses = json.loads(results.read_text())
    if not upstream:
        # These reach Blood, but would pass whatever it answered.
        for test in json.loads(HOLLOW.read_text()):
            if statuses.get(test) == "pass":
                statuses[test] = "vacuous"
    return statuses


def flat(board: Board) -> dict[str, str]:
    return {f"{file}::{name}": status for file, tests in board.items() for name, status in tests.items()}


def load() -> Board:
    return json.loads(SCOREBOARD.read_text())["tests"]


def save(board: dict[str, str]) -> None:
    nested: Board = {}
    for test in sorted(board):
        file, name = test.split("::", 1)
        nested.setdefault(file, {})[name] = board[test]
    commit = json.loads((HERE / "upstream.json").read_text())["commit"]
    SCOREBOARD.write_text(json.dumps({"upstream": commit, "tests": nested}, indent=1, ensure_ascii=False) + "\n")


def passed(board: dict[str, str]) -> int:
    return sum(status == "pass" for status in board.values())


def not_applicable(board: dict[str, str]) -> int:
    return sum(status == "na" for status in board.values())


def gate_steps() -> list[str]:
    """The files under conformance/ that scripts/gate.py runs as checks."""
    sys.path.insert(0, str(REPO / "scripts"))
    import gate

    return [part for step in gate.STEPS for part in step.command if part.startswith("conformance/check_")]


def mapping_problems(board: dict[str, str], na: dict[str, dict]) -> list[str]:
    """Why na.json and the scoreboard's `na` entries are not a valid mapping."""
    problems = [f"{test}: `na` on the scoreboard but not in na.json" for test, status in board.items() if status == "na" and test not in na]
    checks = gate_steps()
    for test, entry in na.items():
        if test not in board:
            problems.append(f"{test}: not an upstream test")
            continue
        if not entry.get("replaces") or not entry.get("covered_by"):
            problems.append(f"{test}: needs `replaces` and `covered_by`")
        for reference in entry.get("covered_by", []):
            file, _, name = reference.partition(": ")
            path = REPO / file
            if file.startswith("src/") and file.endswith(".blood"):
                found = path.is_file() and f'\ntest "{name}" {{' in path.read_text()
            else:
                found = file in checks and f'\n    "{name}": ' in path.read_text()
            if not name or not found:
                problems.append(f"{test}: no Blood test or check scenario `{reference}`")
    return problems


def print_summary(board: Board) -> None:
    for file, tests in board.items():
        print(f"{passed(tests):5} of {len(tests):4}  {file}")
    everything = flat(board)
    print(f"{passed(everything):5} of {len(everything):4}  total")
    print(f"{passed(everything):5} of {len(everything) - not_applicable(everything):4}  applicable ({not_applicable(everything)} N/A)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="*")
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--inventory", action="store_true")
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args()

    if args.summary:
        print_summary(load())
        return 0
    if args.inventory:
        old = flat(load()) if SCOREBOARD.exists() else {}
        upstream = run_pytest([], upstream=True)
        broken = [test for test, status in upstream.items() if status == "fail"]
        if broken:
            sys.exit(f"conformance: upstream fails its own tests, fix the environment first: {broken[:5]}")
        # A test upstream itself skips here cannot tell the two implementations apart.
        save({test: old.get(test, "fail") for test, status in upstream.items() if status == "pass"})
        print_summary(load())
        return 0

    board = flat(load())
    na = json.loads(NA.read_text())
    if args.record:
        board.update({test: "na" for test in na if board.get(test, "pass") != "pass"})
    problems = mapping_problems(board, na)
    problems += [f"{test}: in na.json but not `na` on the scoreboard" for test in na if test in board and board[test] != "na"]
    if problems:
        print("\n".join(problems))
        return 1
    results = run_pytest(args.targets, verbose=bool(args.targets))
    now = {test: results.get(test, "fail") for test in board if not args.targets or test in results}
    regressed = [test for test, status in now.items() if board[test] == "pass" and status != "pass"]
    flaky = []
    if regressed and not args.targets:
        # One retry, alone, so a timing-sensitive test on a busy machine does not block the queue.
        failed = list(regressed)
        retry = run_pytest(failed)
        now.update({test: retry.get(test, "fail") for test in failed})
        flaky = [test for test in failed if now[test] == "pass"]
        regressed = [test for test in failed if now[test] != "pass"]
    # A test that reaches Blood and passes is applicable after all.
    applicable = [test for test, status in now.items() if status == "pass" and test in na]
    gained = [test for test, status in now.items() if status == "pass" and board[test] != "pass"]
    if args.record:
        for test, status in now.items():
            if board[test] != "pass" and test not in na:
                board[test] = status
        save(board)
    before = passed(flat(load())) if not args.record else passed(board) - len(gained)
    after = before + len(gained) - len(regressed)
    print(f"Scoreboard: {before} -> {after} of {len(board)}")
    print(f"Applicable: {after} of {len(board) - not_applicable(board)} ({not_applicable(board)} N/A)")
    for test in applicable:
        print(f"APPLICABLE {test}: it passes against Blood, so take it out of na.json")
    for test in flaky:
        print(f"FLAKY {test}")
    for test in regressed:
        print(f"REGRESSED {test}")
    if gained and not args.record and not args.targets:
        print(f"{len(gained)} new passes are not recorded; run conformance/run.py --record")
    return int(bool(regressed or applicable))


if __name__ == "__main__":
    sys.exit(main())
