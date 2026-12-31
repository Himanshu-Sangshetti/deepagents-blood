"""Random agents and random conversations, run on upstream's package and on Blood: everything a caller can see is the same.

A seed makes an agent (tools, middleware, subagents, backend, permissions, approvals, structured answers, memory, skills),
a conversation with it, and what the scripted model says. `swap/worker.py` compares what each turn returns, streams or
raises, the state and its saved history, the files, and the requests the model gets. A third run moves the thread between
the packages. A seed whose upstream run differs from itself is counted as unstable and not judged.

    check_fuzz_sdk.py                         the seeds the gate runs
    check_fuzz_sdk.py --start 1000 --seeds 500
    check_fuzz_sdk.py --start 7 --seeds 1 --verbose
"""

from __future__ import annotations

import argparse
import difflib
import json
import random
import re
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from typing import Any

from check_swap import MODES, NAMES, Side, lines

TOOL_NAMES = ["lookup", "big", "table", "blocks", "receipt", "fragile", "explode", "finish", "slow", "note", "ask", "report"]
PATHS = ["/a.txt", "/dir/b.py", "/memories/m.md", "/secret/k.txt", "a.txt", "/../x", "~/x", "/dir", "/dir/", "", "/é ü.txt", "/large.txt", "/.hidden", "//a.txt", "/nope"]
TEXTS = ["", "one\n", "one\ntwo\none\n", "  tabs\there\r\nwindows\r\n", "é ☃ 😀\n", "x" * 3000 + "\n", "needle in a line\n" * 40, "<messages>"]
DISK = {"a.txt": "alpha\nneedle\n", "dir/b.py": "def f():\n    return 1\n", "secret/k.txt": "hush\n", "large.txt": "row of a large file\n" * 6000}


def pick(rng: random.Random, items: list[Any], most: int) -> list[Any]:
    return rng.sample(items, rng.randint(0, min(most, len(items))))


def middleware(rng: random.Random) -> list[list[Any]]:
    every = [["recorder", 0], ["stamp", 0], ["bouncer", rng.randint(3, 20)], ["tool_limit", rng.randint(1, 5)], ["model_limit", rng.randint(1, 5)]]
    return [m for m in every if rng.random() < (0.5 if m[0] == "recorder" else 0.15)]


def approvals(rng: random.Random, names: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in pick(rng, names, 2):
        out[name] = rng.choice([True, {"allowed_decisions": ["approve", "reject"]}, {"allowed_decisions": ["approve", "edit", "reject", "respond"], "description": "Look first"}])
    return out


def make_spec(rng: random.Random) -> dict[str, Any]:
    backend = rng.choice(["state", "state", "fs", "shell", "composite"])
    tools = pick(rng, TOOL_NAMES, 6)
    subagents = []
    for name in pick(rng, ["alpha", "beta", "general-purpose"], 2):
        own = pick(rng, TOOL_NAMES, 3)
        compiled = name != "general-purpose" and rng.random() < 0.25
        subagents.append({
            "name": name,
            "compiled": compiled,
            "tools": own,
            "middleware": middleware(rng) if rng.random() < 0.3 else [],
            "response_format": rng.choice([None, None, None, "tool", "schema", "bare"]),
            "interrupt_on": approvals(rng, own) if rng.random() < 0.2 else {},
        })
    rules = []
    if backend != "shell" and rng.random() < 0.25:
        for _ in range(rng.randint(1, 2)):
            rules.append({
                "operations": rng.choice([["read"], ["write"], ["read", "write"]]),
                "paths": [rng.choice(["/secret/**", "/dir/**", "/a.txt", "/**", "/memories/**"])],
                "mode": rng.choice(["allow", "deny", "interrupt"]),
            })
        if backend == "composite":
            rules = []
    memory = ["/AGENTS.md"] if backend in ("fs", "shell") and rng.random() < 0.3 else None
    skills = ["/skills/"] if backend in ("fs", "shell") and rng.random() < 0.3 else None
    disk = dict(DISK) if backend in ("fs", "shell") else {}
    if memory:
        disk["AGENTS.md"] = "Prefer short names.\n"
    if skills:
        disk["skills/release/SKILL.md"] = "---\nname: release\ndescription: How to release\n---\nTag it.\n"
    builtin = ["write_file", "edit_file", "read_file", "execute", "task", "ls"]
    return {
        "backend": backend,
        "tools": tools,
        "middleware": middleware(rng),
        "subagents": subagents,
        "permissions": rules,
        "interrupt_on": approvals(rng, tools + builtin) if rng.random() < 0.35 else {},
        "response_format": rng.choice([None, None, None, "tool", "schema", "bare"]),
        "system_prompt": rng.choice([None, "You help.", "", [{"type": "text", "text": "Block one."}, {"type": "text", "text": "Block two."}]]),
        "memory": memory,
        "skills": skills,
        "name": rng.choice([None, "helper"]),
        "disk": disk,
    }


def custom_call(rng: random.Random, name: str) -> tuple[str, dict[str, Any]]:
    args = {
        "lookup": {"key": "k"},
        "big": {"size": rng.choice([0, 3, 700, 4000])},
        "table": rng.choice([{}, {"rows": 3}]),
        "blocks": {"text": "hi"},
        "receipt": {"item": "tea"},
        "fragile": {"value": rng.choice([-1, 2])},
        "explode": {"value": rng.choice([2, 2, 4, 3])},
        "finish": {"text": "done"},
        "slow": {"query": "q"},
        "note": {"text": rng.choice(["n1", "n2"])},
        "ask": {"question": rng.choice(["why?", "who?"])},
        "report": {"step": 1},
    }[name]
    if rng.random() < 0.05:
        args = rng.choice([{}, {"wrong": 1}, {key: [None] for key in args}])
    return name, args


def file_call(rng: random.Random, shell: bool) -> tuple[str, dict[str, Any]]:
    path = rng.choice(PATHS)
    name = rng.choice(["ls", "read_file", "read_file", "write_file", "edit_file", "glob", "grep", "delete", "write_todos"] + ["execute"] * (3 if shell else 1))
    if name == "ls":
        args: dict[str, Any] = {"path": rng.choice(["/", "/dir", path])}
    elif name == "read_file":
        args = {"file_path": path}
        if rng.random() < 0.4:
            args |= {"offset": rng.choice([0, 1, 2, 100, -1]), "limit": rng.choice([0, 1, 100, -5])}
    elif name == "write_file":
        args = {"file_path": path, "content": rng.choice(TEXTS)}
    elif name == "edit_file":
        args = {"file_path": path, "old_string": rng.choice(["one", "needle", "", "absent", "alpha", "\n"]), "new_string": rng.choice(["1", "", "one"])}
        if rng.random() < 0.3:
            args["replace_all"] = True
    elif name == "glob":
        args = {"pattern": rng.choice(["*", "**/*", "**/*.py", "*.txt", "/dir/*", "[", "{a,b}*", "../*"])}
        if rng.random() < 0.4:
            args["path"] = rng.choice(["/", "/dir", "/nope", path])
    elif name == "grep":
        args = {"pattern": rng.choice(["needle", "one", "return", "(", "é", ""])}
        if rng.random() < 0.5:
            args["output_mode"] = rng.choice(["content", "count", "files_with_matches"])
        if rng.random() < 0.3:
            args["glob"] = rng.choice(["*.py", "**/*.txt"])
        if rng.random() < 0.3:
            args["path"] = rng.choice(["/", "/dir", path])
    elif name == "delete":
        args = {"file_path": path}
    elif name == "write_todos":
        args = {"todos": [{"content": "c", "status": rng.choice(["pending", "in_progress", "completed", "bogus"])}]}
    else:
        args = {"command": rng.choice(["echo hi", "cat a.txt", "exit 2", "printf '%090000d' 1", "seq 1 30000", "echo err >&2; exit 1", "", "echo new >> a.txt"])}
        if rng.random() < 0.2:
            args["timeout"] = rng.choice([0, 5, -1, 100000])
    return name, args


def steps(rng: random.Random, spec: dict[str, Any], script: dict[str, Any], key: str, names: list[str], answer: str | None, *, main: bool) -> list[Any]:
    out: list[Any] = []
    for n in range(rng.randint(0, 3)):
        calls = []
        changed = False
        for i in range(rng.choice([1, 1, 1, 2, 3])):
            what = rng.random()
            if main and what < 0.2:
                sub = f"[{key}.{n}{i}]"
                known = [s["name"] for s in spec["subagents"] if not s["compiled"]] + ["general-purpose"]
                kind = rng.choice(known + [s["name"] for s in spec["subagents"]] + ["ghost"] * (rng.random() < 0.1))
                theirs = next((s for s in spec["subagents"] if s["name"] == kind), None)
                script[sub] = steps(rng, spec, script, f"{key}.{n}{i}", theirs["tools"] if theirs else spec["tools"], theirs and theirs["response_format"], main=False)
                calls.append(("task", {"subagent_type": kind, "description": f"{sub} do it"}))
            elif names and what < 0.6:
                calls.append(custom_call(rng, rng.choice(names)))
            else:
                call = file_call(rng, spec["backend"] == "shell")
                # Writes beside other file calls race on a real folder, in upstream too.
                if spec["backend"] in ("fs", "shell") and call[0] != "write_todos":
                    mutates = call[0] in ("write_file", "edit_file", "delete", "execute")
                    used = [c for c in calls if c[0] not in names and c[0] not in ("task", "write_todos")]
                    if (mutates and used) or changed:
                        continue
                    changed = mutates
                calls.append(call)
        if calls:
            out.append(calls)
    if answer and rng.random() < 0.85:
        title = "Answer"
        if rng.random() < 0.2:
            out.append([(title, {"title": "bad", "count": -1})])
        out.append([(title, {"title": "good", "count": 2})])
    out.append(rng.choice(["Done.", "All done é.", "", '{"title": "t", "count": 1}']))
    return out


def make_turns(rng: random.Random, spec: dict[str, Any], script: dict[str, Any], seed: int) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for t in range(rng.randint(1, 3)):
        key = f"s{seed}t{t}"
        script[f"[{key}]"] = steps(rng, spec, script, key, spec["tools"], spec["response_format"], main=True)
        do = rng.choice(["invoke", "invoke", "ainvoke", "stream", "astream"])
        more: dict[str, Any] = {}
        if do in ("stream", "astream"):
            more["stream_mode"] = rng.choice([MODES, "updates", "values", ["updates", "custom"], "messages", ["tasks", "values"]])
            if rng.random() < 0.3:
                more["subgraphs"] = True
        if rng.random() < 0.08:
            more[rng.choice(["interrupt_before", "interrupt_after"])] = ["tools"]
        turn: dict[str, Any] = {"do": do, "say": f"[{key}] go", "with": more}
        if rng.random() < 0.06:
            turn["config"] = {"recursion_limit": rng.randint(2, 12)}
        turns.append(turn)
        if spec["interrupt_on"] or spec["permissions"] or "ask" in spec["tools"] or any(s["interrupt_on"] or "ask" in s["tools"] for s in spec["subagents"]):
            for _ in range(rng.randint(1, 3)):
                decisions = [rng.choice(["approve", "approve", "edit", "reject", "respond"]) for _ in range(3)]
                turns.append({"do": rng.choice(["invoke", "ainvoke", "stream"]), "decide": decisions, "with": {}})
        for do, chance in (("get_state", 0.6), ("history", 0.25), ("ahistory", 0.1)):
            if rng.random() < chance:
                turns.append({"do": do})
        if rng.random() < 0.08:
            turns.append({"do": "update_state", "values": {"messages": [{"role": "user", "content": "noted", "id": f"u{t}"}]}, "with": rng.choice([{}, {"as_node": "model"}])})
        if rng.random() < 0.08:
            turns.append({"do": "invoke", "back": rng.randint(0, 3)})
    turns.append({"do": "history"})
    return turns


def case(seed: int) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], str]:
    rng = random.Random(seed)
    spec = make_spec(rng)
    script: dict[str, Any] = {}
    turns = make_turns(rng, spec, script, seed)
    return spec, turns, script, rng.choice(["ub", "bu", "uub", "bbu"])


def talk(sides: dict[str, Side], seed: int, order: str, folder: Path, saver: str) -> list[Any]:
    spec, turns, script, _ = case(seed)
    folder.mkdir(parents=True)
    # Once, by the parent: a side that joins a thread later must not bring back a file a turn deleted.
    for name, text in spec["disk"].items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    out = []
    for side in sides.values():
        side.model.script = script
    for i, turn in enumerate(turns):
        which = order[i % len(order)]
        given = {**turn, "app": "fuzz", "spec": spec, "thread": f"seed {seed} {folder.name}", "saver": saver, "folder": str(folder)}
        try:
            out.append(sides[which].take(given))
        except (RuntimeError, BrokenPipeError, OSError, ValueError) as error:
            out.append({"died": str(error).split(" ended the process")[-1]})
            sides[which].process.kill()
            sides[which].model.shutdown()
            sides[which] = Side(which)
            break
    return out


def blank(value: Any) -> str:
    return re.sub(r"<id \d+>", "<id>", json.dumps(value, sort_keys=True))


def place(event: Any, turn: dict[str, Any]) -> tuple[list[str], Any]:
    """The subgraph a streamed event comes from, and what it says."""
    modes = turn.get("with", {}).get("stream_mode", "updates")
    ns: list[str] = []
    if turn.get("with", {}).get("subgraphs"):
        ns, *rest = event
        event = rest if isinstance(modes, list) else rest[0]
    return ns, event[1] if isinstance(modes, list) else event


def beside(data: Any) -> bool:
    """Whether an event of the agent's own graph is one of a tool call, which others of its step may race."""
    if isinstance(data, dict):
        return "tools" in data or data.get("name") == "tools" or "done" in data or "step" in data and len(data) == 1
    return isinstance(data, list) and bool(data) and "ToolMessage" in blank(data[0])


def canon(answer: Any, turn: dict[str, Any]) -> Any:
    """`answer` with the streamed events of calls that run side by side in a fixed order. Upstream sends them as they end.

    Each subgraph keeps its own order.
    """
    if turn["do"] not in ("stream", "astream") and "decide" not in turn or not isinstance(answer.get("gave"), list):
        return answer
    out: list[Any] = []
    groups: dict[str, list[Any]] = {}

    def flush() -> None:
        out.extend(event for group in sorted(groups.values(), key=blank) for event in group)
        groups.clear()

    for n, event in enumerate(answer["gave"]):
        ns, data = place(event, turn)
        if ns or beside(data):
            groups.setdefault(ns[0] if ns else str(n), []).append(event)
        else:
            flush()
            out.append(event)
    flush()
    names: dict[str, str] = {}
    text = re.sub(r"<id \d+>", lambda m: names.setdefault(m[0], f"<id {len(names) + 1}>"), json.dumps({**answer, "gave": out}))
    return json.loads(text)


def differ(seed: int, order: str, want: list[Any], got: list[Any], verbose: bool) -> str | None:
    turns = case(seed)[1]
    for i, (a, b) in enumerate(zip(want, got)):
        a, b = canon(a, turns[i]), canon(b, turns[i])
        if a != b:
            diff = list(difflib.unified_diff(lines(a), lines(b), "upstream", NAMES[order[i % len(order)]], lineterm="", n=3))
            shown = diff if verbose else [line for line in diff[2:] if line[0] != " "][:16]
            return f"  turn {i + 1} {json.dumps(turns[i])[:200]} on {NAMES[order[i % len(order)]]}:\n    " + "\n    ".join(shown)
    return None if len(want) == len(got) else f"  {len(want)} turns upstream, {len(got)} here"


def judge(sides: dict[str, Side], seed: int, work: Path, verbose: bool) -> tuple[str, str]:
    moves = case(seed)[3]
    base = work / str(seed)
    # Folders of one length, so that a path in a text is as long on every run.
    try:
        want = talk(sides, seed, "u", base / "r1", "memory")
        for folder, order, saver in (("r2", "b", "memory"), ("r3", moves, "sqlite")):
            if saver == "sqlite":
                if seed % 4:
                    continue
                reference = talk(sides, seed, "u", base / "r4", f"sqlite:{base}/u.db")
                got = talk(sides, seed, order, base / folder, f"sqlite:{base}/m.db")
            else:
                reference, got = want, talk(sides, seed, order, base / folder, saver)
            found = differ(seed, order, reference, got, verbose)
            if found:
                for again in ("r5", "r6", "r7"):
                    where = "memory" if saver == "memory" else f"sqlite:{base}/{again}.db"
                    if differ(seed, "u", reference, talk(sides, seed, "u", base / again, where), False):
                        return "unstable", ""
                return "fail", f"seed {seed} [{order}]\n{found}"
        return "ok", ""
    finally:
        shutil.rmtree(base, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--seeds", type=int, default=60)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="fuzz-sdk-"))
    pool_of_sides: Queue[dict[str, Side]] = Queue()
    for _ in range(args.jobs):
        pool_of_sides.put({side: Side(side) for side in "ub"})

    def one(seed: int) -> tuple[int, str, str]:
        sides = pool_of_sides.get()
        try:
            return (seed, *judge(sides, seed, work, args.verbose))
        finally:
            pool_of_sides.put(sides)

    counts = {"ok": 0, "fail": 0, "unstable": 0}
    try:
        with ThreadPoolExecutor(args.jobs) as pool:
            for _, verdict, text in pool.map(one, range(args.start, args.start + args.seeds)):
                counts[verdict] += 1
                if text:
                    print(f"FAIL {text}", flush=True)
    finally:
        while not pool_of_sides.empty():
            for side in pool_of_sides.get().values():
                side.close()
        shutil.rmtree(work, ignore_errors=True)
    print(f"fuzz_sdk: {counts['ok']} seeds the same, {counts['fail']} differ, {counts['unstable']} unstable upstream")
    return int(counts["fail"] > 0)


if __name__ == "__main__":
    sys.exit(main())
