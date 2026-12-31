"""Compare streaming with upstream: the same scripted runs, every item of every stream.

The child process runs once against upstream and once against the Blood shim; the parent asserts they stream the same.
Ids are renamed in the order they appear. No network calls.

    .venv/bin/python conformance/check_stream.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"

# Metadata LangGraph adds about its own scheduling and tracing, which Blood has no counterpart of.
METADATA = ("langgraph_node", "langgraph_step", "lc_agent_name", "ls_integration", "ls_provider", "request_id", "tags")


def build(kind: str, done: list[str] | None = None) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    from langchain.agents import create_agent
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.config import get_stream_writer

    from deepagents import create_deep_agent

    class Model(GenericFakeChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
            return self

    def model(*messages: AIMessage) -> Model:
        return Model(messages=iter(messages), stream_delimiter="_")

    def calls(*asked: tuple[str, str, dict[str, Any]]) -> AIMessage:
        return AIMessage(content="", tool_calls=[{"id": i, "name": n, "args": a, "type": "tool_call"} for i, n, a in asked])

    @tool
    def echo(text: str) -> str:
        """Say it back."""
        get_stream_writer()({"echoing": text})
        return text

    class Hooked(AgentMiddleware):
        def before_model(self, state: Any, runtime: Any) -> None:
            return None

        def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
            return None

    ask = {"messages": [HumanMessage("Do something", id="human")]}
    config: dict[str, Any] = {"configurable": {"thread_id": kind}, "tags": ["t1"], "metadata": {"request_id": "r1"}}
    task = lambda i, name: (i, "task", {"description": "Do the work", "subagent_type": name})  # noqa: E731
    if kind == "answer":
        agent = create_deep_agent(model=model(AIMessage("ONE_TWO_THREE", id="a1")), name="supervisor")
    elif kind == "tool":
        agent = create_deep_agent(model=model(calls(("c1", "echo", {"text": "hi"})), AIMessage("done_now")), tools=[echo])
    elif kind == "hooks":
        agent = create_deep_agent(model=model(AIMessage("all_good")), middleware=[Hooked()], checkpointer=InMemorySaver())
    elif kind == "files":
        agent = create_deep_agent(model=model(calls(("c1", "write_file", {"file_path": "/a.txt", "content": "x"})), AIMessage("ok")))
    elif kind == "todos":
        agent = create_deep_agent(
            model=model(calls(("c1", "write_todos", {"todos": [{"content": "a", "status": "pending"}]})), AIMessage("ok"))
        )
    elif kind == "interrupt":
        agent = create_deep_agent(
            model=model(calls(("c1", "echo", {"text": "hi"}))), tools=[echo], interrupt_on={"echo": True}, checkpointer=InMemorySaver()
        )
    elif kind in ("declared", "fork"):
        sub: dict[str, Any] = {"name": "worker", "description": "Works.", "model": model(AIMessage("SUB_RESULT"))}
        sub |= {"mode": "fork"} if kind == "fork" else {"system_prompt": "Work."}
        agent = create_deep_agent(model=model(calls(task("c1", "worker")), AIMessage("PARENT_FINAL")), subagents=[sub], name="supervisor")
        ask = {"messages": [HumanMessage("T-1", id="human"), AIMessage("EARLIER_REPLY", id="earlier"), HumanMessage("Go", id="go")]}
    elif kind == "compiled":
        worker = create_agent(model=model(AIMessage("SUB_RESULT")), name="inner-name")
        agent = create_deep_agent(
            model=model(calls(task("c1", "worker")), AIMessage("PARENT_FINAL")),
            subagents=[{"name": "worker", "description": "Works.", "runnable": worker}],
            name="supervisor",
        )
    elif kind == "resume":
        from langgraph.types import Command

        agent = create_deep_agent(
            model=model(calls(("c1", "echo", {"text": "hi"})), AIMessage("after_resume")),
            tools=[echo],
            interrupt_on={"echo": True},
            checkpointer=InMemorySaver(),
        )
        agent.invoke(ask, config)
        ask = Command(resume={"decisions": [{"type": "approve"}]})
    elif kind == "nested":
        leaf = create_agent(model=model(AIMessage("LEAF_DONE")), name="leaf")
        inner = create_deep_agent(
            model=model(calls(task("c2", "leaf")), AIMessage("INNER_DONE")),
            subagents=[{"name": "leaf", "description": "Works.", "runnable": leaf}],
        )
        agent = create_deep_agent(
            model=model(calls(task("c1", "inner")), AIMessage("PARENT_FINAL")),
            subagents=[{"name": "inner", "description": "Delegates.", "runnable": inner}],
            checkpointer=InMemorySaver(),
        )
    elif kind == "asks":
        from langgraph.types import Command, interrupt

        @tool
        def question() -> str:
            """Ask."""
            return interrupt("which?")

        agent = create_deep_agent(
            model=model(calls(("c1", "echo", {"text": "hi"}), ("c2", "question", {})), AIMessage("answered")),
            tools=[echo, question],
            checkpointer=InMemorySaver(),
        )
        first = list(agent.stream(ask, config, stream_mode="updates"))
        assert first, first
        ask = Command(resume="this")
    elif kind == "stop":

        @tool
        def mark(text: str) -> str:
            """Leave a mark."""
            done.append(text)
            return text

        agent = create_deep_agent(
            model=model(*(calls((f"c{n}", "mark", {"text": n})).model_copy(update={"content": "now"}) for n in ("1", "2")), AIMessage("end")),
            tools=[mark],
        )
    elif kind == "failing":

        @tool
        def boom() -> str:
            """Fail."""
            msg = "tool broke"
            raise RuntimeError(msg)

        agent = create_deep_agent(model=model(calls(("c1", "boom", {}))), tools=[boom])
    else:
        raise AssertionError(kind)
    return agent, ask, config


def scrub(value: Any) -> Any:
    from langchain_core.messages import BaseMessage
    from langgraph.types import Interrupt, Overwrite

    if isinstance(value, BaseMessage):
        out = {"type": value.type, "content": value.content, "id": value.id, "name": value.name}
        if calls := getattr(value, "tool_calls", None):
            out["tool_calls"] = [{k: c[k] for k in ("id", "name", "args")} for c in calls]
        if call := getattr(value, "tool_call_id", None):
            out["tool_call_id"] = call
        return out
    if isinstance(value, Interrupt):
        return {"interrupt": scrub(value.value)}
    if isinstance(value, Overwrite):
        return {"overwrite": scrub(value.value)}
    if isinstance(value, dict):
        # A file's times are those of the run. Blood's approval does not keep `hitl_edited_tool_calls` (docs/COMPONENTS.md).
        return {k: scrub(v) for k, v in value.items() if k not in ("created_at", "modified_at", "hitl_edited_tool_calls")}
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    return value


def shaped(item: Any, *, subgraphs: bool, many: bool, mode: str) -> Any:
    ns: tuple[str, ...] = ()
    if subgraphs:
        ns, item = item[0], item[1:]
        item = item if many else item[0]
    if many:
        mode, data = item
    else:
        data = item
    if mode == "messages":
        message, metadata = data
        data = [type(message).__name__, scrub(message), {k: metadata[k] for k in METADATA if k in metadata}]
    else:
        data = scrub(data)
    return [list(ns), mode, data]


def cases() -> list[tuple[str, Any, bool]]:
    modes: list[Any] = ["updates", "values", "messages", ["messages", "updates"], ["values", "custom"]]
    kinds = ["answer", "tool", "hooks", "files", "todos", "interrupt", "declared", "fork", "compiled", "resume", "nested", "failing", "asks"]
    out = [(kind, mode, False) for kind in kinds for mode in modes]
    return out + [(kind, mode, True) for kind in ("declared", "fork", "compiled", "nested") for mode in modes]


def run_case(kind: str, stream_mode: Any, subgraphs: bool, *, is_async: bool) -> list[Any]:  # noqa: FBT001
    agent, ask, config = build(kind)
    many = isinstance(stream_mode, list)
    options = {"stream_mode": stream_mode, "subgraphs": subgraphs}

    async def collect() -> list[Any]:
        return [item async for item in agent.astream(ask, config, **options)]

    try:
        items = asyncio.run(collect()) if is_async else list(agent.stream(ask, config, **options))
    except Exception as error:  # noqa: BLE001  # Both sides must fail alike.
        return [["error", type(error).__name__, str(error)]]
    return [shaped(item, subgraphs=subgraphs, many=many, mode="" if many else stream_mode) for item in items]


def graphs() -> dict[str, str]:
    """`get_graph`, `nodes` and `stream_channels` of a few agents. The order of edges and channels means nothing."""
    from langchain.agents.middleware import AgentMiddleware, hook_config
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.tools import tool

    from deepagents import create_deep_agent

    @tool
    def echo(text: str) -> str:
        """Say it back."""
        return text

    @tool(return_direct=True)
    def last(text: str) -> str:
        """Say it and stop."""
        return text

    class Jumping(AgentMiddleware):
        def before_agent(self, state: Any, runtime: Any) -> None: ...

        @hook_config(can_jump_to=["end", "model", "tools"])
        def before_model(self, state: Any, runtime: Any) -> None: ...

        def after_model(self, state: Any, runtime: Any) -> None: ...

        @hook_config(can_jump_to=["model"])
        def after_agent(self, state: Any, runtime: Any) -> None: ...

    built: list[dict[str, Any]] = [
        {},
        {"tools": [last, echo]},
        {"middleware": [Jumping()]},
        {"tools": [echo], "interrupt_on": {"echo": True}},
    ]
    out = {}
    for at, options in enumerate(built):
        agent = create_deep_agent(model=GenericFakeChatModel(messages=iter([])), **options)
        graph = agent.get_graph()
        channels = sorted(c for c in agent.stream_channels if c != "hitl_edited_tool_calls")
        edges = sorted((e.source, e.target, e.conditional) for e in graph.edges)
        out[f"graph {at}"] = json.dumps([list(graph.nodes), edges, list(agent.nodes), channels])
    return out


def stops() -> dict[str, str]:
    """A reader that leaves early also stops the run: what the tools had done by then."""
    out = {}
    for mode, take in (("updates", 1), ("updates", 3), ("values", 1), ("messages", 1)):
        for is_async in (False, True):
            done: list[str] = []
            agent, ask, config = build("stop", done)

            async def collect() -> None:
                stream = agent.astream(ask, config, stream_mode=mode)
                left = take
                async for _ in stream:
                    left -= 1
                    if not left:
                        break
                await stream.aclose()

            if is_async:
                asyncio.run(collect())
            else:
                stream = agent.stream(ask, config, stream_mode=mode)
                for _ in range(take):
                    next(stream)
                stream.close()
            out[f"stop {mode} after {take} async={is_async}"] = json.dumps(done)
    return out


def rename(text: str) -> str:
    """Ids are random; keep which are the same."""
    seen: dict[str, str] = {}
    pattern = r"(?:lc_run--|lc_)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:-\d+)?|[0-9a-f]{32}"
    return re.sub(pattern, lambda m: seen.setdefault(m.group(0), f"id{len(seen)}"), text)


def child() -> None:
    out = graphs() | stops()
    for kind, mode, subgraphs in cases():
        for is_async in (False, True):
            name = f"{kind} {mode} subgraphs={subgraphs} async={is_async}"
            out[name] = rename(json.dumps(run_case(kind, mode, subgraphs, is_async=is_async), default=repr))
    print(json.dumps(out))


def results(package: Path) -> dict[str, str]:
    env = {**os.environ, "PYTHONPATH": str(package), "PYTHONDONTWRITEBYTECODE": "1", "ANTHROPIC_API_KEY": "fake", "OPENAI_API_KEY": "fake"}
    done = subprocess.run([sys.executable, __file__, "--child"], env=env, capture_output=True, text=True, check=False, timeout=600)
    if done.returncode:
        sys.exit(f"check_stream: the run against {package} failed:\n{done.stderr[-3000:]}")
    return json.loads(done.stdout.splitlines()[-1])


def main() -> None:
    upstream, ours = results(UPSTREAM), results(SHIM)
    different = [name for name in upstream if json.loads(upstream[name]) != json.loads(ours.get(name, "null"))]
    for name in different[: int(os.environ.get("SHOW", "3"))]:
        theirs, mine = json.loads(upstream[name]), json.loads(ours.get(name, "[]"))
        at = next((i for i, (a, b) in enumerate(zip(theirs, mine)) if a != b), min(len(theirs), len(mine)))
        print(f"--- {name}: {len(theirs)} items upstream, {len(mine)} here; first difference at {at}")
        print("upstream:", json.dumps(theirs[at : at + 2])[:900])
        print("blood:   ", json.dumps(mine[at : at + 2])[:900])
    if different:
        sys.exit(f"check_stream: {len(different)} of {len(upstream)} streams differ: {different}"[:2500])
    print(f"check_stream: {len(upstream)} streams and graphs match upstream")


if __name__ == "__main__":
    child() if "--child" in sys.argv else main()
