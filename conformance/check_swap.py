"""The swap itself: applications written on upstream's public API, run unchanged on upstream and on Blood.

`swap/apps.py` has the applications. Each scenario here is a conversation with one of them, turn by turn, and everything a
caller can see of a turn has to be the same: what it returns, streams or raises, the state and its history, the files, and
the requests the model gets.

Then the same conversations move between the packages halfway, on real checkpointers: a thread one side wrote goes on with
the other, and back. Each turn still has to give what it gives when upstream runs all of them.

    check_swap.py                  every scenario
    check_swap.py --only TEXT      those whose name has TEXT in it
    check_swap.py --verbose        the whole difference of each failure
"""

import argparse
import difflib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
REPO = HERE.parent
sys.path[:0] = [str(HERE / "fake_model"), str(HERE / "swap")]
sys.path.append(str(REPO / ".upstream/swap-deps"))
import script
import server

SIDES = {"u": REPO / ".upstream/repo/libs/deepagents", "b": HERE / "shim"}
NAMES = {"u": "upstream", "b": "Blood"}
MODES = ["values", "updates", "messages", "custom", "tasks"]
YES = {"type": "approve"}
ANA = {"context": {"name": "Ana", "language": "Dutch"}}

LOOK = {"do": "get_state"}
HISTORY = {"do": "history"}


def say(text: str, do: str = "invoke", **more: Any) -> dict[str, Any]:
    return {"do": do, "say": text, "with": more}


def resume(value: Any, do: str = "invoke", **more: Any) -> dict[str, Any]:
    return {"do": do, "resume": value, "with": more}


def decide(*decisions: dict[str, Any], do: str = "invoke") -> dict[str, Any]:
    return resume({"decisions": list(decisions)}, do)


EDIT = {"type": "edit", "edited_action": {"name": "refund", "args": {"order": "A1", "amount": 5}}}
NO = {"type": "reject", "message": "too much"}

# By name: the application, then its turns.
SCENARIOS: dict[str, tuple[str, list[dict[str, Any]]]] = {
    "tools and state": ("desk", [say("where is A1"), LOOK, say("thanks", "ainvoke"), HISTORY, {"do": "ahistory"}, {"do": "aget_state"}]),
    "approve": ("desk", [say("refund A1"), LOOK, decide(YES), say("thanks"), LOOK]),
    "edit": ("desk", [say("refund A1", "ainvoke"), decide(EDIT, do="ainvoke"), LOOK]),
    "reject one of two": ("desk", [say("refund both"), LOOK, decide(YES, NO), LOOK, HISTORY]),
    "leave a question open": ("desk", [say("refund A1"), say("thanks"), LOOK]),
    "a tool fails": ("desk", [say("refund badly"), {**decide(YES), "raises": "ValueError"}, LOOK, {"do": "invoke", "raises": "ValueError"}, say("thanks")]),
    "bad calls": ("desk", [say("wrong arguments"), LOOK]),
    "files in the state": ("desk", [say("write a note"), say("read the note", "ainvoke"), LOOK]),
    "stop before the tools": ("desk", [say("where is A1", interrupt_before=["tools"]), LOOK, {"do": "invoke"}, LOOK]),
    "change the state": ("desk", [
        say("where is A1"), {"do": "update_state", "values": {"ticket": "changed"}}, say("where is A1"),
        {"do": "update_state", "values": {"messages": [{"role": "user", "content": "thanks"}]}, "with": {"as_node": "model"}}, HISTORY,
    ]),
    "go back": ("desk", [say("where is A1"), say("thanks"), {"do": "invoke", "back": 5}, LOOK]),
    "back to the start": ("desk", [say("where is A1"), {"do": "invoke", "back": -1}, HISTORY]),
    **{
        f"leave after {n}": ("desk", [{**say("where is A1", do, stream_mode="updates"), "leave": n}, LOOK, {"do": "invoke"}, LOOK])
        for n, do in enumerate(["stream", "astream", "stream", "astream", "stream", "astream", "stream"], 1)
    },
    "stream": ("desk", [say("where is A1", "stream", stream_mode=MODES), say("refund only", "astream", stream_mode=MODES), resume({"decisions": [YES]}, "stream", stream_mode="updates")]),
    "subagents side by side": ("team", [say("weigh and file", "ainvoke"), LOOK, say("ask nobody")]),
    "structured answers": ("team", [say("let the judge decide", "ainvoke"), {**say("let the judge ramble", "ainvoke"), "raises": "StructuredOutputValidationError"}, LOOK]),
    "a tool asks twice": ("team", [say("print it yourself"), LOOK, resume("yes"), LOOK, resume("Ana"), LOOK]),
    "a subagent asks": ("team", [say("let the editor print"), LOOK, resume("yes"), resume("Ana"), LOOK]),
    "two subagents ask": ("team", [say("ask two editors"), LOOK, {"do": "invoke", "answers": ["no", "yes"]}, {"do": "invoke", "answers": ["Ana", "Bo"]}, LOOK]),
    "stream subagents": ("team", [say("let the editor print", "stream", stream_mode=["updates", "messages"], subgraphs=True), resume("yes", "stream", stream_mode="updates", subgraphs=True)]),
    "structured report": ("report", [say("write the report", **ANA), LOOK, say("write another", "ainvoke", **ANA), LOOK]),
    "report stream": ("report", [say("write the report", "astream", stream_mode=["custom", "updates"], **ANA)]),
    "code and shell": ("coder", [say("make it two"), say("what changed"), LOOK]),
    "forbidden files": ("archive", [say("open the secret"), LOOK, decide(YES), LOOK]),
}
# What cannot move: the report's notes are in the memory of one process.
STAY = ("structured report", "report stream")
TURN_LIMIT = 60
# Which side runs each turn, over and over.
MOVES = ("ub", "bu", "uub", "bbu")


class Side:
    """A process of one package, and the model server that hears it."""

    def __init__(self, side: str) -> None:
        self.model = server.start(script=script.SCRIPT)
        command = [str(REPO / ".venv/bin/python"), str(HERE / "swap/worker.py"), str(SIDES[side])]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def take(self, turn: dict[str, Any]) -> dict[str, Any]:
        self.model.log.clear()
        self.process.stdin.write(json.dumps({**turn, "url": self.model.url}) + "\n")
        self.process.stdin.flush()
        # A turn that hangs ends its process, and the check with it.
        clock = threading.Timer(TURN_LIMIT, self.process.kill)
        clock.start()
        line = self.process.stdout.readline()
        clock.cancel()
        if not line:
            raise RuntimeError(f"{turn} ended the process with {self.process.wait()}")
        # Calls that run side by side reach the model in any order.
        asked = sorted((json.dumps(e["request"], sort_keys=True) for e in self.model.log), key=lambda r: (len(r), r))
        folder = Path(turn["folder"])
        files = {str(p.relative_to(folder)): p.read_text() for p in sorted(folder.rglob("*")) if p.is_file()}
        answer = json.loads(line.replace(json.dumps(turn["thread"]), '"THREAD"'))
        return {**answer, "asked": [json.loads(r.replace(str(folder), "FOLDER")) for r in asked], "files": files}

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(30)
        self.model.shutdown()


def talk(sides: dict[str, Side], name: str, order: str, saver: str, folder: Path) -> list[dict[str, Any]]:
    """The turns of a scenario on one thread, each by the side `order` names, over and over."""
    app, turns = SCENARIOS[name]
    folder.mkdir(parents=True)
    out = []
    for i, turn in enumerate(turns):
        side = sides[order[i % len(order)]]
        gave = side.take({**turn, "app": app, "thread": f"{name}, {order}", "saver": saver, "folder": str(folder)})
        if gave.get("raised", [None])[0] != turn.get("raises"):
            gave["unexpected"] = f"{gave.get('raised')} {gave.get('text')}"
        out.append(gave)
    return out


def lines(turn: Any) -> list[str]:
    return json.dumps(turn, indent=1, sort_keys=True, ensure_ascii=False).splitlines()


def differences(name: str, order: str, want: list[Any], got: list[Any], *, verbose: bool) -> list[str]:
    found = []
    for i, (a, b) in enumerate(zip(want, got, strict=True)):
        for gave in (a, b):
            if "unexpected" in gave:
                found.append(f"  turn {i + 1} raised {gave['unexpected']}")
        if a == b:
            continue
        turn = SCENARIOS[name][1][i]
        diff = list(difflib.unified_diff(lines(a), lines(b), "upstream", NAMES[order[i % len(order)]], lineterm="", n=3))
        shown = diff if verbose else [line for line in diff[2:] if line[0] != " "][:24]
        found.append(f"  turn {i + 1} {json.dumps(turn)[:150]} on {NAMES[order[i % len(order)]]}:\n    " + "\n    ".join(shown))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="")
    parser.add_argument("--saver", choices=["memory", "sqlite", "postgres", "counting"])
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    names = [n for n in SCENARIOS if args.only in n]
    work = Path(tempfile.mkdtemp(prefix="swap-"))
    database = None
    failed = 0

    def report(title: str, found: list[str]) -> None:
        nonlocal failed
        failed += bool(found)
        if found:
            print(f"FAIL {title}\n" + "\n".join(found), flush=True)

    def group(saver: str) -> list[tuple[str, list[str]]]:
        """Every scenario on one checkpointer: whole on each side, and moved between them."""
        nonlocal database
        where = saver
        if saver in ("sqlite", "counting"):
            where = f"{saver}:{work / saver}.db"
        elif saver == "postgres":
            import pixeltable_pgserver

            database = pixeltable_pgserver.get_server(work / "postgres")
            where = f"postgres:{database.get_uri()}"
        sides = {side: Side(side) for side in SIDES}
        out = []
        try:
            for name in names:
                want = talk(sides, name, "u", where, work / saver / name / "u")
                moves = MOVES if saver != "memory" and name not in STAY else ()
                for order in ("b", *moves):
                    got = talk(sides, name, order, where, work / saver / name / order)
                    out.append((f"{name} [{saver}, {order}]", differences(name, order, want, got, verbose=args.verbose)))
        finally:
            for side in sides.values():
                side.close()
        return out

    savers = [args.saver] if args.saver else ["memory", "sqlite", "postgres", "counting"]
    total = 0
    try:
        with ThreadPoolExecutor(len(savers)) as pool:
            for results in pool.map(group, savers):
                total += len(results)
                for title, found in results:
                    report(title, found)
    finally:
        if database is not None:
            database.cleanup()
        shutil.rmtree(work, ignore_errors=True)
    print(f"swap: {total - failed} of {total} conversations are the same")
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
