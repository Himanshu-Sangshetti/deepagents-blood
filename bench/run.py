#!/usr/bin/env python3
"""Python deepagents against deepagents-blood, on the same scripted model server.

    run.py                      every case, both implementations; prints a table
    run.py --save NAME          also writes bench/results/NAME.json (raw samples and machine)
    run.py --against BINARY     compare this build with another one; exit 1 if it is clearly worse

It measures two implementations, not two languages. Each sample starts N processes together and ends when the last
one exits. The two sides alternate, and the side that goes first alternates too.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "conformance"))

from fake_model import server  # noqa: E402

# name: (scenario, processes, subagents, model delay in seconds, samples)
CASES = {
    "1 agent": ("files", 1, 0, 0.0, 15),
    "10 processes": ("files", 10, 0, 0.0, 7),
    "50 processes": ("files", 50, 0, 0.0, 5),
    "50 subagents in 1 process": ("parallel", 1, 50, 0.0, 7),
    "1 agent, 500 ms model": ("files", 1, 0, 0.5, 3),
    "50 processes, 500 ms model": ("files", 50, 0, 0.5, 3),
}
GNU_TIME = "/usr/bin/time" if sys.platform == "linux" else "gtime"

Sample = dict[str, float]


def blood(binary: Path):
    def command(root: str, url: str) -> tuple[list[str], dict[str, str]]:
        tools = str(REPO / "assets/tools_default.json")
        return [str(binary), "run"], {"ROOT": root, "URL": f"{url}/chat/completions", "MODEL": "fake", "TOOLS_FILE": tools, "PROMPT": "do the task"}

    return command


def python(root: str, url: str) -> tuple[list[str], dict[str, str]]:
    package = str(REPO / ".upstream/repo/libs/deepagents")
    return [str(REPO / ".venv/bin/python"), str(HERE / "python_agent.py")], {"ROOT": root, "BASE_URL": url, "PYTHONPATH": package}


def children_cpu() -> float:
    """CPU seconds of every child waited for so far. Includes about a millisecond of GNU time per process."""
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def sample(side, case: str) -> Sample:
    scenario, processes, tasks, delay, _ = CASES[case]
    model = server.start(scenario, tasks=tasks, delay=delay)
    with tempfile.TemporaryDirectory() as tmp:
        running = []
        cpu = children_cpu()
        started = time.perf_counter()
        for i in range(processes):
            root = Path(tmp, f"root{i}")
            root.mkdir()
            command, env = side(str(root), model.url)
            # GNU time, not os.wait4 here: on Linux a child's peak RSS starts from this process's own size.
            report = ["-o", f"{tmp}/{i}", "-f", "%M"]
            running.append(
                subprocess.Popen([GNU_TIME, *report, *command], env={**os.environ, **env}, stdout=subprocess.DEVNULL)
            )
        codes = [process.wait() for process in running]
        wall = time.perf_counter() - started
        used = children_cpu() - cpu
        model.shutdown()
        model.server_close()
        want = 5 if scenario == "files" else 2 + 2 * tasks
        if any(codes) or len(model.log) != want * processes:
            sys.exit(f"bench: {case}: exit codes {set(codes)}, {len(model.log)} model requests, wanted {want * processes}")
        rss = sum(int(Path(tmp, str(i)).read_text()) for i in range(processes))
    return {
        "wall_ms": wall * 1000,
        "cpu_ms": used * 1000,
        "rss_mb": rss / 1024,
    }


def median(samples: list[Sample]) -> Sample:
    return {key: statistics.median(s[key] for s in samples) for key in samples[0]}


def measure(sides: dict, cases: list[str]) -> dict[str, dict[str, list[Sample]]]:
    results = {}
    for case in cases:
        for side in sides.values():
            sample(side, case)  # warm the page cache and Python's bytecode
        rows = {name: [] for name in sides}
        for i in range(CASES[case][-1]):
            for name in list(sides)[:: 1 if i % 2 == 0 else -1]:
                rows[name].append(sample(sides[name], case))
        results[case] = rows
        print(f"bench: {case} done", file=sys.stderr)
    return results


def ms(value: float) -> str:
    return f"{value / 1000:.2f} s" if value >= 1000 else f"{value:.1f} ms" if value < 100 else f"{value:.0f} ms"


def table(results: dict[str, dict[str, list[Sample]]]) -> str:
    names = list(next(iter(results.values())))
    lines = ["| case | " + " | ".join(f"{name} wall / CPU / peak RSS" for name in names) + " |", "|---|" + "---|" * len(names)]
    for case, rows in results.items():
        cells = [median(rows[name]) for name in names]
        lines.append(
            f"| {case} | " + " | ".join(f"{ms(c['wall_ms'])} / {ms(c['cpu_ms'])} / {c['rss_mb']:.1f} MB" for c in cells) + " |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--save", metavar="NAME")
    parser.add_argument("--against", type=Path, metavar="BINARY")
    args = parser.parse_args()
    here = blood(REPO / "deepagents")

    if args.against:
        results = measure({"before": blood(args.against.resolve()), "after": here}, [c for c in CASES if "500 ms" not in c])
        print(table(results))
        worse = []
        for case, rows in results.items():
            old, new = median(rows["before"]), median(rows["after"])
            # Both a ratio and a floor: small cases are only a few milliseconds of scheduler noise.
            if new["wall_ms"] > old["wall_ms"] * 1.3 and new["wall_ms"] - old["wall_ms"] > 5:
                worse.append(f"{case}: wall {ms(old['wall_ms'])} -> {ms(new['wall_ms'])}")
            if new["rss_mb"] > old["rss_mb"] * 1.2 and new["rss_mb"] - old["rss_mb"] > 1:
                worse.append(f"{case}: peak RSS {old['rss_mb']:.1f} -> {new['rss_mb']:.1f} MB")
        for line in worse:
            print(f"REGRESSED {line}")
        return int(bool(worse))

    results = measure({"Python": python, "Blood": here}, list(CASES))
    print(table(results))
    if args.save:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()
        machine = {"platform": platform.platform(), "cpus": os.cpu_count(), "python": platform.python_version()}
        data = {"commit": commit, "machine": machine, "samples": results}
        (HERE / "results" / f"{args.save}.json").write_text(json.dumps(data, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
