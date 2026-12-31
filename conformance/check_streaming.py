"""Streams of the same agents from upstream and from Blood, event by event.

Upstream's tests look at a handful of events. Here every event of every mode counts, sync and async: its order, its
namespace, its metadata, what is saved when the reader leaves, and what callbacks hear.

    check_streaming.py            compare all cases
    check_streaming.py worker ... one side's events, on stdout
"""

import asyncio
import difflib
import os
import re
import subprocess
import sys
import threading
import warnings
from pathlib import Path

HERE = Path(__file__).parent
SIDES = {"upstream": HERE.parent / ".upstream/repo/libs/deepagents", "blood": HERE / "shim"}
MODES = ["values", "updates", "messages", "custom", "tasks", "checkpoints", "debug"]
# `counters_since_delta_snapshot` belongs to LangGraph's delta storage, which Blood does not use.
UNSTABLE = ("counters_since_delta_snapshot", "timestamp")


def worker() -> None:
    warnings.simplefilter("ignore")
    from deepagents import create_deep_agent
    from langchain.agents import create_agent
    from langchain.agents.structured_output import ProviderStrategy, ToolStrategy
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
    from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
    from langchain_core.tools import StructuredTool, tool
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.config import get_stream_writer
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.types import Command
    from pydantic import BaseModel

    ran = []

    class Weather(BaseModel):
        """The weather."""

        text: str

    class Model(BaseChatModel):
        """Gives `replies` in turn, word by word when streamed. With `gate` it waits for it after the first word."""

        replies: list = []
        gate: object = None

        @property
        def _llm_type(self) -> str:
            return "scripted"

        def bind_tools(self, tools, **kwargs):
            return self

        def _reply(self):
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=self._reply())])

        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
            reply = self._reply()
            pieces = [AIMessageChunk(content=word) for word in reply.content.split()]
            for i, call in enumerate(reply.tool_calls):
                piece = {"name": call["name"], "args": repr(call["args"]).replace("'", '"'), "id": call["id"], "index": i, "type": "tool_call_chunk"}
                pieces.append(AIMessageChunk(content="", tool_call_chunks=[piece]))
            for i, piece in enumerate(pieces):
                if i == 1 and self.gate is not None:
                    print("the first token came first:", self.gate.wait(10))
                chunk = ChatGenerationChunk(message=piece)
                if run_manager:
                    run_manager.on_llm_new_token(piece.content, chunk=chunk)
                yield chunk

    @tool
    def add(a: int, b: int) -> str:
        """Add."""
        ran.append(a)
        get_stream_writer()({"adding": a, "class": object})
        return str(a + b)

    @tool
    def boom() -> str:
        """Break."""
        raise ValueError("bad")

    @tool
    def leave() -> Command:
        """Go to the parent's node `b`."""
        return Command(goto="b", graph=Command.PARENT)

    def asks(*calls: tuple) -> AIMessage:
        return AIMessage("", tool_calls=[{"name": n, "args": a, "id": i, "type": "tool_call"} for n, a, i in calls])

    def config(**more):
        return {"configurable": {"thread_id": "t"}, "tags": ["T"], "metadata": {"k": "v"}, **more}

    def agent(replies, **options):
        return create_deep_agent(**{"model": Model(replies=replies), "tools": [add, boom, leave], "checkpointer": InMemorySaver(), "name": "boss", **options})

    def adding(**options):
        return agent([asks(("add", {"a": 1, "b": 2}, "c1")), AIMessage("all done here")], **options)

    def answering(**options):
        call = ("Weather", {"text": "sunny"}, "w1")
        return agent([asks(("Weather", {"wrong": 1}, "w0")), asks(call)], **{"response_format": ToolStrategy(Weather), **options})

    def providing():
        return agent([AIMessage('{"text": "sunny"}')], response_format=ProviderStrategy(Weather))

    def delegating(worker_spec):
        return agent([asks(("task", {"description": "do", "subagent_type": "w"}, "c3")), AIMessage("all done")], subagents=[worker_spec])

    def declared():
        replies = [asks(("add", {"a": 5, "b": 5}, "s1")), AIMessage("sub answer")]
        return {"name": "w", "description": "d", "system_prompt": "p", "model": Model(replies=replies), "tools": [add]}

    def raw():
        graph = StateGraph(MessagesState)
        graph.add_node("inner", create_agent(model=Model(replies=[AIMessage("raw answer")]), name="deep"))
        graph.add_edge(START, "inner")
        return {"name": "w", "description": "d", "runnable": graph.compile()}

    def parent(child):
        graph = StateGraph(MessagesState)
        graph.add_node("a", child)
        graph.add_node("b", lambda _state: {"messages": [AIMessage("b ran", id="b")]})
        graph.add_edge(START, "a")
        graph.add_edge("a", END)
        return graph.compile(checkpointer=InMemorySaver())

    def plain(value):
        if isinstance(value, BaseMessage):
            return f"{type(value).__name__}({value.content!r}, id={bool(value.id)}, calls={len(getattr(value, 'tool_calls', []))}, name={value.name})"
        if isinstance(value, dict):
            return {k: plain(v) for k, v in sorted(value.items()) if k not in UNSTABLE}
        return type(value)(plain(v) for v in value) if type(value) in (list, tuple) else value

    def show(value) -> str:
        ids = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]{22}|[0-9a-f]{32}"
        return re.sub(r"0x[0-9a-f]+", "0x", re.sub(ids, "ID", str(plain(value))))

    def given():
        return {"messages": [HumanMessage("hi", id="h")]}

    async def collect(graph, given_config, options, each):
        stream = graph.astream(given(), given_config, **options)
        async for event in stream:
            if each(event):
                break
        await stream.aclose()

    def streamed(graph, way: str, each, given_config=None, **options) -> None:
        given_config = config() if given_config is None else given_config
        if way == "async":
            asyncio.run(collect(graph, given_config, options, each))
            return
        for event in graph.stream(given(), given_config, **options):
            if each(event):
                break

    def case(name: str, build, given_config=None, **options) -> None:
        for way in ("sync", "async"):
            print("==", name, way)
            try:
                streamed(build(), way, lambda event: print(show(event)), given_config, **options)
            except Exception as error:  # noqa: BLE001
                print("raised", type(error).__name__, show(str(error)))

    class Heard(BaseCallbackHandler):
        def on_chain_start(self, serialized, inputs, *, tags=None, metadata=None, **kwargs):
            print("chain", kwargs.get("name"), sorted(tags or []), sorted(metadata or {}))

        def on_chain_end(self, outputs, **kwargs):
            print("chain ended", type(outputs).__name__)

        def on_chain_error(self, error, **kwargs):
            print("chain failed", type(error).__name__)

        def on_chat_model_start(self, serialized, messages, *, tags=None, **kwargs):
            print("model", len(messages[0]), sorted(tags or []))

        def on_llm_end(self, response, **kwargs):
            print("model ended")

        def on_tool_start(self, serialized, text, **kwargs):
            print("tool", kwargs.get("name"))

        def on_tool_end(self, output, **kwargs):
            print("tool ended")

    case("every mode", adding, stream_mode=MODES)
    case("no mode", adding)
    case("version 2", adding, stream_mode=["values", "messages", "updates"], version="v2")
    case("unknown mode", adding, stream_mode="nope")
    case("one key", adding, stream_mode=["values", "updates"], output_keys="messages")
    case("some keys", adding, stream_mode=["values", "updates"], output_keys=["messages"])
    case("a bad key", adding, stream_mode="values", output_keys=["nokey"])
    case("no thread", lambda: adding(checkpointer=None), {}, stream_mode=MODES)
    case("subagent", lambda: delegating(declared()), stream_mode=["values", "updates", "messages", "custom", "tasks"], subgraphs=True)
    case("hidden subagent", lambda: delegating(declared()), stream_mode=["messages", "updates", "custom"])
    case("raw graph", lambda: delegating(raw()), stream_mode=["values", "updates", "messages"], subgraphs=True)
    case("hidden raw graph", lambda: delegating(raw()), stream_mode=["messages", "updates"])
    case("as a node", lambda: parent(adding(checkpointer=None)), stream_mode=["values", "updates", "messages", "custom", "tasks"], subgraphs=True)
    case("as a hidden node", lambda: parent(adding(checkpointer=None)), stream_mode=["updates", "messages", "custom"])
    case("to the parent", lambda: parent(agent([asks(("leave", {}, "c1"))], checkpointer=None)), stream_mode="updates")
    case("a tool fails", lambda: agent([asks(("boom", {}, "c1"))]), stream_mode=MODES)
    case("the model fails", lambda: agent([RuntimeError("model died")]), stream_mode=MODES)
    case("a structured answer", answering, stream_mode=MODES)
    case("a provider's answer", providing, stream_mode=MODES)
    case("step limit", adding, config(recursion_limit=3), stream_mode=["updates", "checkpoints"])
    case("no steps", adding, config(recursion_limit=0))

    asking = adding(interrupt_on={"add": True})
    print("== a question and its answer")
    for start in (given(), Command(resume={"decisions": [{"type": "approve"}]})):
        for event in asking.stream(start, config(), stream_mode=MODES):
            print(show(event))

    for way in ("sync", "async"):
        for mode in ("updates", "messages", "values"):
            for wanted in (1, 2, 3, 4):
                ran.clear()
                graph, seen = adding(), []

                def enough(event, seen=seen, wanted=wanted) -> bool:
                    seen.append(event)
                    return len(seen) == wanted

                streamed(graph, way, enough, stream_mode=mode)
                state = graph.get_state(config())
                print("== left", way, mode, wanted, ran, state.next, len(state.values.get("messages", [])))

    for way in ("sync", "async"):
        gate = threading.Event()
        print("== tokens arrive", way)
        streamed(agent([], model=Model(replies=[AIMessage("one two three")], gate=gate)), way, lambda _event, gate=gate: gate.set(), stream_mode="messages")

    for way in ("invoke", "ainvoke", "stream"):
        print("== callbacks", way)
        graph, listening = delegating(declared()), config(callbacks=[Heard()])
        if way == "invoke":
            graph.invoke(given(), listening)
        elif way == "ainvoke":
            asyncio.run(graph.ainvoke(given(), listening))
        else:
            streamed(graph, "sync", lambda _event: None, listening, stream_mode="messages")

    stops = [
        {"interrupt_before": ["tools"]},
        {"interrupt_after": ["tools"]},
        {"interrupt_before": "*"},
        {"interrupt_after": "*"},
        {"interrupt_before": "tools", "interrupt_after": ("model",)},
        {"interrupt_before": ["__start__"]},
        {"interrupt_after": ["__start__"]},
        {"interrupt_before": ["nope"], "interrupt_after": []},
    ]

    def paused(build, options, way) -> None:
        """Go on from each stop until the run is over."""
        ran.clear()
        graph = build()
        for turn in range(12):
            start = given() if turn == 0 else None
            try:
                if way == "invoke":
                    print(show(graph.invoke(start, config(), **options)))
                elif way == "ainvoke":
                    print(show(asyncio.run(graph.ainvoke(start, config(), version="v2", **options))))
                elif way == "stream":
                    for event in graph.stream(start, config(), stream_mode=MODES, **options):
                        print(show(event))
                else:

                    async def follow(start=start) -> None:
                        async for event in graph.astream(start, config(), stream_mode=["values", "updates"], **options):
                            print(show(event))

                    asyncio.run(follow())
            except Exception as error:  # noqa: BLE001
                print("raised", type(error).__name__, show(str(error)))
                return
            state = graph.get_state(config())
            print("-- stopped", sorted(ran), state.next, len(state.values.get("messages", [])), [(t.name, len(t.interrupts)) for t in state.tasks])
            if not state.next:
                return

    for options in stops:
        for way in ("invoke", "ainvoke", "stream", "astream"):
            print("== breakpoints", options, way)
            paused(adding, options, way)
    print("== a breakpoint after a question")
    paused(lambda: adding(interrupt_on={"add": True}), {"interrupt_before": ["model"]}, "stream")
    for way in ("invoke", "stream"):
        print("== a breakpoint without a checkpointer", way)
        graph = adding(checkpointer=None)
        print(show(graph.invoke(given(), interrupt_before=["tools"]) if way == "invoke" else list(graph.stream(given(), interrupt_before=["tools"]))))

    def asking_inner(**options):
        inner = adding(checkpointer=None)

        @tool
        def inside() -> str:
            """Run another agent."""
            if options:
                print("inner", show(inner.invoke(given(), **options)))
            for event in [] if options else inner.stream(given()):
                print("inner", show(event))
            return "ran it"

        return agent([asks(("inside", {}, "c1"), ("add", {"a": 7, "b": 1}, "c2")), AIMessage("outer done")], tools=[inside, add])

    for way in ("stream", "invoke"):
        print("== a breakpoint inside a tool", way)
        paused(lambda: asking_inner(interrupt_before=["tools"]), {}, way)
    print("== a stream without a mode inside a tool")
    paused(asking_inner, {}, "invoke")

    for options in (
        {"stream_mode": "updates"},
        {"stream_mode": ["messages", "updates"]},
        {"stream_mode": []},
        {"stream_mode": "values", "output_keys": "messages"},
        {"stream_mode": "values", "output_keys": ["messages"], "version": "v2"},
        {"stream_mode": "updates", "version": "v2"},
    ):
        print("== invoke with", options)
        print(show(adding().invoke(given(), config(), **options)), show(asyncio.run(adding().ainvoke(given(), config(), **options))))
    case("an empty list of modes", adding, stream_mode=[])

    async def told(graph, start, **options) -> None:
        async for e in graph.astream_events(start, config(), version="v2", **options):
            print(e["event"], e["name"], sorted(e["tags"]), {k: show(v) for k, v in e["data"].items()} if e["event"] == "on_chain_stream" else sorted(e["data"]))

    for build in (adding, lambda: delegating(declared()), lambda: adding(interrupt_on={"add": True}), lambda: agent([asks(("boom", {}, "c1"))])):
        print("== events")
        try:
            asyncio.run(told(build(), given()))
        except Exception as error:  # noqa: BLE001
            print("raised", type(error).__name__, show(str(error)))
    print("== events up to a breakpoint")
    asyncio.run(told(adding(), given(), interrupt_before=["tools"]))

    def raising(error, is_async):
        def fail() -> str:
            """Fail."""
            raise error

        async def afail() -> str:
            """Fail."""
            raise error

        return agent([asks(("fail", {}, "c1"))], tools=[StructuredTool.from_function(coroutine=afail, name="fail") if is_async else StructuredTool.from_function(fail)])

    for error in (GeneratorExit(), asyncio.CancelledError(), BaseException("base")):
        for own in (False, True):
            for mode in (None, "messages", "updates"):
                graph = raising(error, own)

                async def limited(graph=graph, mode=mode) -> None:
                    async with asyncio.timeout(20):
                        if mode is None:
                            await graph.ainvoke(given(), config())
                        else:
                            async for _ in graph.astream(given(), config(), stream_mode=mode):
                                pass

                try:
                    asyncio.run(limited())
                except BaseException as raised:  # noqa: BLE001
                    print("== a tool raises", type(error).__name__, own, mode, "->", type(raised).__name__, raised)
                if not own:
                    try:
                        raising(error, own).invoke(given(), config()) if mode is None else list(raising(error, own).stream(given(), config(), stream_mode=mode))
                    except BaseException as raised:  # noqa: BLE001
                        print("== a tool raises", type(error).__name__, "sync", mode, "->", type(raised).__name__, raised)

    for options in ({}, {"interrupt_on": {"add": True}}, {"response_format": ToolStrategy(Weather)}, {"response_format": ProviderStrategy(Weather)}):
        graph = adding(**options)
        print("== shape", graph.config, graph.name, list(graph.channels), graph.stream_channels, graph.output_channels, graph.input_channels)
        print({k: type(v).__name__ for k, v in graph.channels.items()})
        drawn = graph.get_graph()
        print([(n.id, n.name, n.metadata) for n in drawn.nodes.values()], drawn.edges, sorted(graph.get_input_jsonschema()["properties"]))
        print(drawn.draw_mermaid())
        print(show(graph.with_config({"tags": ["x"]}, recursion_limit=5).config))


def side(name: str) -> list[str]:
    env = {**os.environ, "PYTHONPATH": str(SIDES[name])}
    done = subprocess.run([sys.executable, __file__, "worker"], env=env, capture_output=True, text=True, timeout=300, check=False)
    if done.returncode:
        sys.exit(f"streaming: {name} failed\n{done.stderr[-3000:]}")
    return done.stdout.splitlines()


def main() -> int:
    upstream, blood = side("upstream"), side("blood")
    wrong = 0
    for kind, i1, i2, j1, j2 in difflib.SequenceMatcher(None, upstream, blood, autojunk=False).get_opcodes():
        if kind == "equal":
            continue
        wrong += 1
        where = next((line for line in reversed(upstream[: i1 + 1]) if line.startswith("==")), "")
        print(where, *(f"  upstream: {line}" for line in upstream[i1:i2]), *(f"  blood:    {line}" for line in blood[j1:j2]), sep="\n")
    print(f"streaming: {len(upstream)} lines, {'the same' if not wrong else 'not the same'}")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(worker() if sys.argv[1:2] == ["worker"] else main())
