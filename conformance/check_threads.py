"""Threads in an SQLite file outlive the process: runs are killed at any moment and go on in another process.

Upstream's tests only keep threads in memory. Here the client names a file instead of giving a checkpointer, so Blood's own
SQLite store is what survives.

    check_threads.py            run every check
    check_threads.py worker ... one process of a check
"""

import json
import os
import random
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

sys.path.insert(0, str(Path(__file__).parent / "shim"))

STEPS = 12


def worker(folder: Path, thread: str, action: str) -> None:
    """One process: start, continue or answer. It prints the outcome as JSON."""
    from deepagents.graph import create_deep_agent
    from langchain.agents.middleware import AgentMiddleware
    from langchain.agents.middleware.types import AgentState
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool
    from langgraph.types import Command

    log = folder / f"{thread}.log"

    class Model(GenericFakeChatModel):
        """Asks for step after step, by what the conversation already holds."""

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            done = sum(m.type == "tool" for m in messages)
            if done >= STEPS:
                self.messages = iter([AIMessage("finished")])
            else:
                calls = [{"name": "note", "args": {"n": done + i}, "id": f"c{done + i}"} for i in range(2)]
                self.messages = iter([AIMessage("", tool_calls=calls)])
            return super()._generate(messages, stop, run_manager, **kwargs)

    @tool
    def note(n: int) -> str:
        """Write a line."""
        with log.open("a") as f:
            f.write(f"{n}\n")
        if action == "die" and n == 5:
            os.kill(os.getpid(), signal.SIGKILL)
        time.sleep(0.01)
        return f"noted {n} " + "x" * 200

    class State(AgentState):
        odd: Annotated[object, "anything"]

    names = ("FilesystemMiddleware", "SubAgentMiddleware", "SummarizationMiddleware", "AnthropicPromptCachingMiddleware",
             "BedrockPromptCachingMiddleware", "FireworksPromptCachingMiddleware", "OpenAIPromptCachingMiddleware",
             "UnsupportedContentMiddleware", "ModelRefusalMiddleware")
    agent = create_deep_agent(
        model=Model(messages=iter([])), tools=[note], middleware=[type(n, (AgentMiddleware,), {})() for n in names],
        checkpointer=SimpleNamespace(blood_sqlite=str(folder / "threads.sqlite")), state_schema=State,
        interrupt_on={"note": {"allowed_decisions": ["approve"], "when": lambda r: action in ("ask", "answer")}},
    )
    config = {"configurable": {"thread_id": thread}, "max_concurrency": 1}
    given = {"messages": "go"}
    if action == "odd":
        given["odd"] = (1, 2)
    elif action == "answer":
        given = Command(resume={"decisions": [{"type": "approve"}] * 2})
    elif agent.get_state(config).values:
        given = None
    out = agent.invoke(given, config)
    said = [m.content.split(" x")[0] for m in out["messages"]]
    print(json.dumps({"said": said, "asked": len(out.get("__interrupt__", ()))}))


def start(folder: Path, thread: str, action: str) -> subprocess.Popen[str]:
    command = [sys.executable, __file__, "worker", str(folder), thread, action]
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def finish(process: subprocess.Popen[str]) -> dict:
    out, errors = process.communicate(timeout=60)
    assert process.returncode == 0, errors[-2000:]
    return json.loads(out)


def whole(said: list[str]) -> None:
    assert said[0] == "go" and said[-1] == "finished", said
    assert [s for s in said if s.startswith("noted")] == [f"noted {n}" for n in range(STEPS)], said


def lines(folder: Path, thread: str) -> list[int]:
    return [int(n) for n in (folder / f"{thread}.log").read_text().split()]


def killed_in_a_tool(folder: Path) -> None:
    process = start(folder, "die", "die")
    process.communicate(timeout=60)
    assert process.returncode == -signal.SIGKILL
    assert lines(folder, "die") == list(range(6))
    whole(finish(start(folder, "die", "run"))["said"])
    assert lines(folder, "die") == [*range(6), *range(5, STEPS)], "only the call that was cut short runs again"


def killed_at_any_moment(folder: Path) -> None:
    seed = random.randrange(10**6)
    dice = random.Random(seed)
    for _ in range(12):
        process = start(folder, "any", "run")
        try:
            process.communicate(timeout=0.8 + dice.random() * 0.8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
    whole(finish(start(folder, "any", "run"))["said"])
    ran = lines(folder, "any")
    assert sorted(set(ran)) == list(range(STEPS)), (seed, ran)


def asked_and_answered(folder: Path) -> None:
    for action in ("ask", *["answer"] * (STEPS // 2 - 1)):
        out = finish(start(folder, "ask", action))
        assert out["asked"] == 1, out
        before = (folder / "ask.log").read_text() if (folder / "ask.log").exists() else ""
    assert len(before.split()) == STEPS - 2
    whole(finish(start(folder, "ask", "answer"))["said"])
    assert lines(folder, "ask") == list(range(STEPS))


def many_processes(folder: Path) -> None:
    running = [start(folder, f"p{i}", "run") for i in range(6)]
    for process in running:
        whole(finish(process)["said"])


def odd_values(folder: Path) -> None:
    process = start(folder, "odd", "odd")
    _, errors = process.communicate(timeout=60)
    assert "TypeError: a value of the client's own type cannot be kept in an SQLite checkpoint" in errors, errors[-2000:]


def main() -> None:
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        for check in (killed_in_a_tool, killed_at_any_moment, asked_and_answered, many_processes, odd_values):
            check(folder)
        with sqlite3.connect(folder / "threads.sqlite") as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    print("threads: ok")


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    else:
        main()
