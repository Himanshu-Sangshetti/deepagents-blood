#!/usr/bin/env python3
"""The steps of scripts/check.sh, run side by side.

    gate.py                 run every step; exit 1 if any fails or cannot run
    gate.py --only NAME...  run some steps alone, taking what they need as already built
    gate.py --list          print the step names

Each step writes to build/gate/NAME.log, which is printed when it fails. GATE_JOBS sets how many processors to fill; by
default it is those the process may run on, or fewer when a cgroup CPU quota allows less.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LOGS = REPO / "build/gate"
PROBES = ("mcp", "chat", "async", "video")
PY = ".venv/bin/python"


def quota(root: Path = Path("/sys/fs/cgroup"), member: Path = Path("/proc/self/cgroup")) -> int | None:
    """The whole processors the tightest `cpu.max` above this process allows, at least 1, or None without a limit."""
    try:
        own = next(line[3:] for line in member.read_text().splitlines() if line.startswith("0::"))
    except (OSError, StopIteration):
        return None
    folder, limits = root / own.strip("/"), []
    for at in (folder, *folder.parents):
        try:
            most, period = (at / "cpu.max").read_text().split()
        except OSError:
            most = "max"
        if most != "max":
            limits.append(max(1, int(most) // int(period)))
        if at == root:
            break
    return min(limits, default=None)


CPUS = len(getattr(os, "sched_getaffinity", lambda _: range(os.cpu_count() or 1))(0))
JOBS = int(os.environ.get("GATE_JOBS") or min(CPUS, quota() or CPUS))
RUN_SHARDS = 4


@dataclass
class Step:
    name: str
    command: list[str]
    needs: tuple[str, ...] = ("build", "setup")
    #: Processors it keeps busy.
    weight: int = 1
    #: Steps that run Blood's compiler take turns, so only one of them uses its store and memory at a time.
    compiles: bool = False
    env: dict[str, str] | None = None
    #: Print the whole log even when the step passes.
    show: bool = False
    #: Runs with nothing beside it, for checks that time processes and lose the race on a busy machine.
    alone: bool = False


def check(name: str, needs: tuple[str, ...] = ("build", "setup"), **more: object) -> Step:
    return Step(name, [PY, f"conformance/{name}.py"], needs, **more)


def pytest(name: str, *files: str, needs: tuple[str, ...] = ("build", "setup"), shim: bool = True) -> Step:
    command = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", *(f"conformance/{file}.py" for file in files)]
    return Step(name, command, needs, env={"PYTHONPATH": "conformance/shim"} if shim else None)


def probe(name: str) -> str:
    return str(LOGS / f"{name}-probe")


def packages() -> list[Step]:
    """Steps for each package under libs/, found by its conformance/package.json, so adding one edits nothing here."""
    tool = ["python3", "conformance/packages.py"]
    # One binary serves every package, so they share one compile.
    steps = [Step("packages-lint", [*tool, "lint"], needs=("setup",)), Step("packages-build", [*tool, "build"], needs=(), compiles=True)]
    for config in sorted((REPO / "libs").glob("**/conformance/package.json")):
        key = config.parent.parent.relative_to(REPO / "libs").as_posix()
        slug = key.replace("/", "-")
        steps += [
            Step(f"pkg-{slug}-setup", [*tool, "setup", key], needs=("setup",)),
            Step(f"pkg-{slug}", [*tool, "run", key], needs=("build", "packages-build", f"pkg-{slug}-setup"), weight=2,
                 show=True, env={"CONFORMANCE_JOBS": "2"}),
        ]
    return steps


# In the order they are started when there is room: what others wait for, then the longest.
STEPS = [
    Step("setup", ["sh", "-c", "conformance/setup.sh && python3 -c 'import sys; sys.path.insert(0, \"conformance/scripted\"); "
                               "import sides; sides.ensure_python()'"], needs=()),
    Step("build", ["blood", "build"], needs=(), weight=2, compiles=True),
    Step("probes", ["sh", "-c", " && ".join(f"blood build deepagents.{n}_probe.main -o '{probe(n)}'" for n in PROBES)],
         needs=("build",), compiles=True),
    Step("examples", ["blood", "build", "text_to_sql_agent.main", "-o", str(LOGS / "text-to-sql-agent")],
         needs=("build",), compiles=True),
    # pytest's own count of processors does not see a quota.
    Step("conformance", ["python3", "conformance/run.py"], weight=max(1, JOBS // 2), show=True,
         env={"CONFORMANCE_JOBS": os.environ.get("CONFORMANCE_JOBS") or str(JOBS)} if JOBS < CPUS else None),
    *(Step(f"check_run-{i}", [PY, "conformance/check_run.py", "--shard", f"{i}/{RUN_SHARDS}"]) for i in range(1, RUN_SHARDS + 1)),
    Step("blood-check", ["blood", "check"], needs=(), weight=2, compiles=True),
    Step("blood-lint", ["blood", "lint"], needs=(), compiles=True),
    Step("blood-test", ["blood", "test"], needs=(), weight=2, compiles=True),
    # After the SDK's compiles, which the rest wait for; each package's steps are small.
    *packages(),
    check("check_cli"),
    check("check_threads"),
    check("check_api"),
    check("check_streaming"),
    check("check_stream"),
    Step("check_mcp", ["python3", "conformance/check_mcp.py"], ("build", "probes", "setup"),
         env={"DEEPAGENTS_MCP_PROBE": probe("mcp")}),
    check("check_async_subagents", ("build", "probes", "setup"), env={"DEEPAGENTS_ASYNC_PROBE": probe("async")}),
    check("check_chat_models", ("build", "probes", "setup"), env={"DEEPAGENTS_CHAT_PROBE": probe("chat")}),
    pytest("test_parity", "test_parity", needs=("setup",), shim=False),
    check("check_examples", ("build", "examples", "setup")),
    check("check_shell"),
    check("check_wheel"),
    check("fuzz_glob"),
    check("fuzz_run"),
    pytest("test_runtime-semantics-checkpoints", "test_runtime", "test_agent_semantics", "test_checkpoints", "test_structured_output"),
    check("check_permissions"),
    check("check_filesystem"),
    check("check_builtin_profiles"),
    check("check_video", ("build", "probes", "setup"), env={"DEEPAGENTS_VIDEO_PROBE": probe("video")}),
    check("fuzz_video", ("build", "probes", "setup"), env={"DEEPAGENTS_VIDEO_PROBE": probe("video")}),
    check("check_memory"),
    check("check_composite"),
    Step("scripted", ["python3", "conformance/scripted/run.py"]),
    check("check_rubric"),
    check("check_summarization"),
    check("check_skills"),
    pytest("test_kept_messages", "test_kept_messages"),
    pytest("test_saved_threads", "test_saved_threads"),
    check("check_rpc"),
    check("check_store"),
    check("check_hosted"),
    check("check_backends"),
    pytest("test_summarization", "test_summarization"),
    pytest("test_runtime", "test_runtime"),
    check("check_sandbox"),
    Step("parity", ["python3", "scripts/parity.py"], needs=("setup",)),
    check("check_containment"),
    check("check_profiles"),
    check("check_small_middleware"),
    check("check_graph"),
    Step("check_long_run", ["python3", "conformance/check_long_run.py"]),
    Step("lint_shim", ["python3", "conformance/lint_shim.py"], needs=()),
    check("check_swap"),
    check("check_fuzz_sdk", weight=2),
    Step("test_e2e", ["python3", "conformance/scripted/test_e2e.py"], alone=True),
]


def report(step: Step, code: int, seconds: float) -> None:
    log = LOGS / f"{step.name}.log"
    text = log.read_text(errors="replace").rstrip()
    print(f"{'ok  ' if code == 0 else 'FAIL'} {step.name:36} {seconds:6.1f}s  {log.relative_to(REPO)}")
    if code:
        print(f"---- {step.name}: exit {code}: {' '.join(step.command)}\n{text}\n---- end of {step.name}")
    elif step.show:
        print(text)
    sys.stdout.flush()


def run(steps: list[Step]) -> list[str]:
    """Run the steps as their needs are met; return those that failed or could not run."""
    waiting, running, passed, failed = list(steps), {}, set(), []
    selected = {step.name for step in steps}
    try:
        while waiting or running:
            for step in list(waiting):
                needs = selected.intersection(step.needs)
                if needs.intersection(failed):
                    waiting.remove(step)
                    failed.append(step.name)
                    print(f"SKIP {step.name}: needs {', '.join(sorted(needs.intersection(failed)))}", flush=True)
                    continue
                if not needs <= passed or (step.compiles and any(other.compiles for other, _ in running.values())):
                    continue
                busy = sum(JOBS if other.alone else other.weight for other, _ in running.values())
                if running and busy + (JOBS if step.alone else step.weight) > JOBS:
                    # Nothing later goes ahead of it, or small steps would keep a wide one waiting to the end.
                    break
                waiting.remove(step)
                with (LOGS / f"{step.name}.log").open("w") as log:
                    process = subprocess.Popen(step.command, cwd=REPO, env={**os.environ, **(step.env or {})},
                                               stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                running[process] = step, time.monotonic()
            time.sleep(0.05)
            for process in [process for process in running if process.poll() is not None]:
                step, started = running.pop(process)
                report(step, process.returncode, time.monotonic() - started)
                if process.returncode:
                    failed.append(step.name)
                else:
                    passed.add(step.name)
    finally:
        for process in running:
            process.terminate()
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="+", metavar="NAME", choices=[step.name for step in STEPS])
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list:
        print("\n".join(step.name for step in STEPS))
        return 0
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(128 + number))
    LOGS.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    steps = [step for step in STEPS if not args.only or step.name in args.only]
    failed = run(steps)
    print(f"gate: {len(steps) - len(failed)} of {len(steps)} steps passed in {time.monotonic() - started:.0f}s")
    if failed:
        print(f"gate: FAILED: {', '.join(failed)}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
