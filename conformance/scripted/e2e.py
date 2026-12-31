"""Run the end-to-end tasks: the gate on Blood alone, and the head-to-head against upstream Python."""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

import live
import report
import sides
import tasks
from fake_model import server

RESULTS = sides.HERE / "results"
BASELINE = RESULTS / "scripted.json"
MODEL = "gpt-4.1-mini"
SCRIPTED_NOTE = (
    "The model is a local script, so tokens are an estimate (four characters each), made the same way for both."
)
LIVE_NOTE = (
    "Tokens are what the provider reported. Work and total include waiting for the model. "
    "One response can overshoot a cap by the usage it reports; the run stops as soon as the reported total passes it."
)
SCRIPTED_DIVERGENCE = "Every request body is compared as JSON, in order. Random session ids and times are masked first."
LIVE_DIVERGENCE = "From the first run on each side. A real model varies, so a difference here is not a defect by itself."


def pack(outcome: sides.Outcome, blobs: dict) -> str:
    """The key of an outcome in `blobs`. Equal outcomes, such as repeated scripted runs, share one entry."""
    data = dataclasses.asdict(dataclasses.replace(outcome, times=[]))
    data["requests"] = report.pack(data["requests"], blobs)
    for holder in (data, *data["steps"]):
        holder["files"] = {name: report.store(text, blobs) for name, text in holder["files"].items()}
    return report.store(data, blobs)


def unpack(key: str, blobs: dict) -> sides.Outcome:
    data = blobs[key]

    def files(packed: dict) -> dict:
        return {name: blobs[key] for name, key in packed.items()}

    steps = [sides.Step(step["answer"], step["pending"], files(step["files"])) for step in data["steps"]]
    requests = copy.deepcopy(report.unpack(data["requests"], blobs))
    return sides.Outcome(**{**data, "steps": steps, "files": files(data["files"]), "requests": requests})


def dump(data: dict) -> str:
    """The raw results as JSON, with one line per blob."""
    head = json.dumps({key: value for key, value in data.items() if key != "blobs"}, indent=1, ensure_ascii=False)
    blobs = ",\n".join(f"{json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}" for key, value in data["blobs"].items())
    return f'{head.removesuffix("}").rstrip()},\n "blobs": {{\n{blobs}\n}}\n}}\n'


def unproven(task: tasks.Task, good: sides.Outcome) -> list[str]:
    """The wrong results that the task's check would accept."""
    accepted = []
    for name, change in task.wrong.items():
        bad = copy.deepcopy(good)
        change(bad)
        if not tasks.failed(task, bad):
            accepted.append(name)
    return accepted


def run_once(side, task: tasks.Task, provider: live.Provider | None) -> tuple[sides.Outcome, dict]:
    model = live.start(provider) if provider else server.start(script=task.script, delay=task.delay)
    try:
        outcome, cost = sides.perform(side, task, model, model_name=MODEL, limit=900 if provider else 60)
        if provider:
            outcome = live.redact(outcome, provider.key)
        return outcome, cost
    finally:
        model.shutdown()
        model.server_close()


def live_refusal(task: tasks.Task, provider: live.Provider | None) -> str:
    """Live mode refuses every task without namespace isolation, and every task whose agent can run commands."""
    if provider is None:
        return ""
    if not sides.isolation_available():
        return "no user and PID namespace isolation available"
    if "shell" in task.needs:
        return "tasks whose agent can run commands are refused in live mode"
    return ""


def gate() -> int:
    """Blood against the recorded Python run. A task or a request match that was recorded must still hold."""
    data = json.loads(BASELINE.read_text())
    known, blobs, bad = data["tasks"], data["blobs"], 0
    with tempfile.TemporaryDirectory(prefix="e2e-gate-") as tmp:
        side = sides.Blood(sides.link_commands(Path(tmp, "bin")), sides.install_blood(Path(tmp, "blood")))
        for task in tasks.TASKS:
            recorded = known.get(task.name)
            if recorded is None:
                print(f"FAIL {task.name}: not in {BASELINE.name}; run run.py --compare")
                bad += 1
                continue
            python = unpack(recorded["python"][0]["outcome"], blobs)
            python.times = recorded["python"][0].get("times", [])
            problems = [f"Python: {reason}" for reason in tasks.failed(task, python)]
            problems += [f"the check accepts a wrong result: {name}" for name in unproven(task, python)]
            if missing := side.missing(task):
                if task.name in passing(data):
                    problems.append("it passed before and is now marked as blocked")
                print(f"{'FAIL' if problems else '--  '} {task.name}: blocked: {', '.join(missing)}")
            else:
                outcome, _ = run_once(side, task, None)
                problems += tasks.failed(task, outcome)
                where = report.divergence(python.requests, outcome.requests)
                if where and not recorded["divergence"]:
                    problems.append(where)
                note = f" (known difference: {where})" if where and not problems else ""
                print(f"{'FAIL' if problems else 'ok  '} {task.name}{note}")
            for problem in problems:
                print(f"  {problem}")
            bad += bool(problems)
    return int(bad > 0)


def passing(data: dict) -> set[str]:
    return {name for name, t in data["tasks"].items() if t["blood"] and not any(s["failed"] for s in t["blood"])}


def lowered(old: dict, new: dict) -> list[str]:
    """What the new results lose against the old ones."""
    lost = [f"{name}: passed before" for name in sorted(passing(old) - passing(new))]
    for name in sorted(passing(old) & passing(new)):
        if new["tasks"][name]["divergence"] and not old["tasks"][name]["divergence"]:
            lost.append(f"{name}: sent the same requests as Python before")
    return lost


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=sides.REPO, env=sides.clean_env(), capture_output=True, text=True, check=True
    ).stdout.strip()


def compare(name: str, repeat: int, only: list[str], provider: live.Provider | None) -> int:
    """Set both sides up from nothing, run every task on both, and write the raw results and the report."""
    chosen = [task for task in tasks.TASKS if not only or task.name in only]
    if unknown := set(only) - {task.name for task in chosen}:
        sys.exit(f"e2e: no such task: {', '.join(sorted(unknown))}")
    target = RESULTS / f"{name}.json"
    if target == BASELINE and (provider or only):
        sys.exit(f"e2e: {BASELINE.name} is the gate's record: all tasks, scripted. Choose another name.")
    commit = git("rev-parse", "HEAD") + ("+changes" if git("status", "--porcelain") else "")
    sides.setup()
    pair = sides.Python(sides.SETUP / "bin"), sides.Blood(sides.SETUP / "bin")
    blobs: dict = {}
    data = {
        "name": name,
        "mode": "live" if provider else "scripted",
        "model": provider.model if provider else MODEL,
        "repeat": repeat,
        "commit": commit,
        "upstream": json.loads((sides.REPO / "conformance/upstream.json").read_text())["commit"],
        "machine": {"platform": platform.platform(), "cpus": os.cpu_count(), "python": sides.python_version()},
        "token_note": LIVE_NOTE if provider else SCRIPTED_NOTE,
        "divergence_note": LIVE_DIVERGENCE if provider else SCRIPTED_DIVERGENCE,
        "stopped": "",
        "tasks": {},
        "blobs": blobs,
    }
    problems = []
    for task in chosen:
        missing = pair[1].missing(task)
        rows: dict[str, list[dict]] = {side.name: [] for side in pair}
        outcomes: dict[str, list[sides.Outcome]] = {side.name: [] for side in pair}
        refusal = live_refusal(task, provider)
        if refusal:
            data["tasks"][task.name] = {
                "source": task.source,
                "note": task.note,
                "missing": [sides.MISSING[need] for need in missing],
                "divergence": "",
                "refused": refusal,
                **rows,
            }
            print(f"e2e: {task.name} refused: {refusal}", file=sys.stderr)
            continue
        for i in range(repeat):
            for side in pair[:: 1 if i % 2 == 0 else -1]:
                # A scripted run shows that a blocked task really fails. With a real model that is only waste.
                if data["stopped"] or (provider and side.missing(task)):
                    continue
                outcome, cost = run_once(side, task, provider)
                if provider and provider.budget.exhausted:
                    data["stopped"] = f"the cap was reached in {task.name} on {side.name}; that run is not counted"
                    continue
                outcomes[side.name].append(outcome)
                row = {"failed": tasks.failed(task, outcome), "cost": cost, "outcome": pack(outcome, blobs)}
                if task.timed:
                    row["times"] = outcome.times
                rows[side.name].append(row)
        python, blood = outcomes["python"], outcomes["blood"]
        where = report.divergence(python[0].requests, blood[0].requests) if python and blood else ""
        data["tasks"][task.name] = {
            "source": task.source,
            "note": task.note,
            "missing": [sides.MISSING[need] for need in missing],
            "divergence": where,
            **rows,
        }
        print(f"e2e: {task.name} done", file=sys.stderr)
        if not provider:
            problems += [f"{task.name}: Python fails: {row['failed']}" for row in rows["python"] if row["failed"]]
            problems += [f"{task.name}: the check accepts a wrong result: {wrong}" for wrong in unproven(task, python[0])]
            for other in python[1:]:
                if noise := report.divergence(python[0].requests, other.requests):
                    problems.append(f"{task.name}: Python does not repeat itself: {noise}")
    if provider:
        data["spent"] = {"calls": provider.budget.calls, "tokens": provider.budget.tokens}
        data = live.redact(data, provider.key)
    text = report.render(data)
    print(text)
    if target.exists() and target == BASELINE:
        problems += lowered(json.loads(target.read_text()), data)
    if problems:
        print("\n".join(["e2e: nothing written:", *problems]), file=sys.stderr)
        return 1
    RESULTS.mkdir(exist_ok=True)
    target.write_text(dump(data))
    target.with_suffix(".md").write_text(text)
    return int(bool(data["stopped"]))
