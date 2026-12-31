"""Marshalling for a run's events: what Blood tells goes to who reads it, and what callbacks hear goes to Blood.

Blood makes every event and decides who sees it. See src/rpc/events.blood.
"""

from __future__ import annotations

import asyncio
import collections
import contextvars
import itertools
import queue
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import asdict
from typing import Any
from uuid import UUID, uuid4

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, LLMResult
from langchain_core.tracers._streaming import _StreamingCallbackHandler
from langchain_core.utils.input import get_bolded_text, get_colored_text
from langgraph.types import Command

END = object()


class ReaderLeftError(Exception):
    """Nobody reads the run's events any more."""


class Told:
    """Objects Blood only passes on, each until it comes back."""

    def __init__(self) -> None:
        self.objects: dict[int, Any] = {}
        self.numbers = itertools.count()

    def keep(self, value: Any) -> dict[str, int]:
        number = next(self.numbers)
        self.objects[number] = value
        return {"told": number}

    def take(self, value: Any, load: Callable[[Any], Any]) -> Any:
        return self.objects.pop(value["told"]) if isinstance(value, dict) and "told" in value else load(value)


def _messages_in(value: Any) -> list[BaseMessage]:
    """The messages in what a node was given or returned, as `StreamMessagesHandler` looks for them."""
    if isinstance(value, Command):
        value = value.update
    if isinstance(value, BaseMessage):
        return [value]
    if isinstance(value, dict):
        return [m for v in value.values() for m in ([v] if isinstance(v, BaseMessage) else v if isinstance(v, (list, tuple)) else ()) if isinstance(m, BaseMessage)]
    if isinstance(value, (list, tuple)):
        return [m for v in value for m in (_messages_in(v) if isinstance(v, Command) else [v]) if isinstance(m, BaseMessage)]
    return []


class Listener(BaseCallbackHandler, _StreamingCallbackHandler):
    """Tells Blood what the models and graphs inside a run do. `own` has the runs Blood knows of by itself."""

    run_inline = True

    def __init__(self, tell: Callable[[dict[str, Any]], None], encode: Callable[[Any], Any], told: Told, *, subgraphs: bool) -> None:
        self.tell = tell
        self.encode = encode
        self.told = told
        self.subgraphs = subgraphs
        self.own: set[UUID] = set()
        self.nodes: set[UUID] = set()

    def tap_output_aiter(self, run_id: UUID, output: AsyncIterator[Any]) -> AsyncIterator[Any]:
        return output

    def tap_output_iter(self, run_id: UUID, output: Iterator[Any]) -> Iterator[Any]:
        return output

    def message(self, run_id: UUID, message: BaseMessage, *, once: bool) -> None:
        message.id = str(uuid4()) if message.id is None else message.id
        self.tell({"on": "message", "run": str(run_id), "id": message.id, "message": self.told.keep(message), "once": once})

    def on_chat_model_start(self, serialized: Any, messages: Any, *, run_id: UUID, tags: list[str] | None = None, metadata: dict[str, Any] | None = None, **kwargs: Any) -> None:
        self.tell({"on": "start", "run": str(run_id), "metadata": self.encode(metadata or {}), "tags": tags or []})

    def on_llm_new_token(self, token: str, *, chunk: Any = None, run_id: UUID, **kwargs: Any) -> None:
        if isinstance(chunk, ChatGenerationChunk):
            self.message(run_id, chunk.message, once=False)

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        if response.generations and response.generations[0] and isinstance(found := response.generations[0][0], ChatGeneration):
            self.message(run_id, found.message, once=True)
        self.tell({"on": "end", "run": str(run_id)})

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        self.tell({"on": "end", "run": str(run_id)})

    def on_chain_start(self, serialized: Any, inputs: Any, *, run_id: UUID, tags: list[str] | None = None, metadata: dict[str, Any] | None = None, **kwargs: Any) -> None:
        name = kwargs.get("name")
        if run_id in self.own or not metadata or name is None or name != metadata.get("langgraph_node"):
            return
        self.nodes.add(run_id)
        ids = [m.id for m in _messages_in(inputs) if m.id is not None]
        self.tell({"on": "start", "run": str(run_id), "node": name, "metadata": self.encode(metadata), "tags": tags or [], "ids": ids})

    def on_chain_end(self, response: Any, *, run_id: UUID, **kwargs: Any) -> None:
        if run_id in self.nodes:
            self.nodes.discard(run_id)
            for message in _messages_in(response):
                self.message(run_id, message, once=True)
            self.tell({"on": "end", "run": str(run_id)})

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        if run_id in self.nodes:
            self.nodes.discard(run_id)
            self.tell({"on": "end", "run": str(run_id)})


def _tupled(value: Any) -> Any:
    return tuple(_tupled(v) for v in value) if isinstance(value, list) else value


class _Shared:
    """The conversation as events show it. The reader gets the same objects each time, as LangGraph's does."""

    def __init__(self, wire: Any) -> None:
        self.wire = wire
        self.messages: list[BaseMessage] = []

    def read(self, first: int, count: int) -> list[BaseMessage]:
        end = first + count
        self.messages += [self.wire.load(raw) for raw in self.wire.host.messages[len(self.messages) : end]]
        return self.messages[first:end]


class Events:
    """Decodes a run's events and puts each where Blood says it goes."""

    def __init__(self, wire: Any, saver_config: Callable[[str, str | None], dict[str, Any]], loaded: dict[str, Any], outer: Callable[[Any], None] | None, output_key: str | None) -> None:
        self.wire = wire
        self.saver_config = saver_config
        self.loaded = loaded
        self.outer = outer
        self.output_key = output_key
        self.told = Told()
        self.metadata: dict[str, dict[str, Any]] = {}
        self.shared = _Shared(wire)
        self.put: Callable[[Any], None] = lambda _event: None

    def __call__(self, frame: dict[str, Any]) -> None:
        ns, mode, data = tuple(frame["ns"]), frame["mode"], frame["data"]
        if not frame["to"]:
            self.told.take(data["message"], lambda _value: None)
            return
        event = (ns, mode, self.decode(mode, data))
        if "own" in frame["to"]:
            self.put(event)
        if "outer" in frame["to"]:
            self.outer(event)

    def decode(self, mode: str, data: Any) -> Any:
        if "told" in data:
            return self.told.take(data, self.wire.decode)
        return getattr(self, mode)(data)

    def messages(self, data: dict[str, Any]) -> tuple[BaseMessage, dict[str, Any]]:
        if "metadata" in data:
            metadata = self.wire.decode(data["metadata"])
            for key in ("langgraph_triggers", "langgraph_path"):
                if key in metadata:
                    metadata[key] = _tupled(metadata[key])
            if "run" in data:
                self.metadata[data["run"]] = metadata
        else:
            metadata = self.metadata[data["run"]]
        return self.told.take(data["message"], lambda raw: self.wire.load({**raw, "id": data["id"]})), metadata

    def _shown(self, data: Any) -> Any:
        """Channels by name, or the one `output_keys` names, bare."""
        if isinstance(data, dict) and "__interrupt__" in data:
            rest = {k: v for k, v in data.items() if k != "__interrupt__"}
            return {**self.wire.state(rest, self.shared), "__interrupt__": self.wire.interrupts(data["__interrupt__"])}
        if self.output_key is not None:
            return self.wire.state({self.output_key: data}, self.shared)[self.output_key]
        return self.wire.state(data, self.shared)

    values = _shown

    def updates(self, data: dict[str, Any]) -> dict[str, Any]:
        def node(key: str, value: Any) -> Any:
            if key == "__interrupt__":
                return self.wire.interrupts(value)
            if key == "__metadata__" or value is None:
                return value
            return [self._shown(v) for v in value] if isinstance(value, list) and self.output_key is None else self._shown(value)

        return {k: node(k, v) for k, v in data.items()}

    def _result(self, raw: dict[str, Any]) -> dict[str, Any]:
        def written(key: str, value: Any) -> Any:
            if isinstance(value, dict) and "$writes" in value:
                return {"$writes": [self.wire.state({key: v})[key] for v in value["$writes"]]}
            return self.wire.state({key: value})[key]

        return {k: written(k, v) for k, v in raw.items()}

    def _asked(self, raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [asdict(i) for i in self.wire.interrupts(raw)]

    def tasks(self, data: dict[str, Any]) -> dict[str, Any]:
        if "result" in data:
            return {**data, "error": self.wire.decode(data["error"]), "result": self._result(data["result"]), "interrupts": self._asked(data["interrupts"])}
        given = data["input"]
        out = {**data, "input": self.wire.state(given, self.shared) if isinstance(given, dict) else self.wire.decode(given), "triggers": tuple(data["triggers"])}
        if "metadata" in data:
            out["metadata"] = self.wire.decode(data["metadata"])
        return out

    def checkpoints(self, data: dict[str, Any]) -> dict[str, Any]:
        def config(checkpoint_id: str | None) -> dict[str, Any] | None:
            if checkpoint_id is None:
                return None
            keys = self.saver_config(data["ns"], checkpoint_id)["configurable"]
            return {"configurable": {k: v for k, v in keys.items() if not k.startswith("__pregel_")}}

        def task(raw: dict[str, Any]) -> dict[str, Any]:
            out = dict(raw)
            if "result" in raw:
                out["result"] = self._result(raw["result"])
            if "interrupts" in raw:
                out["interrupts"] = tuple(self._asked(raw["interrupts"]))
            return out

        return {
            "config": config(data["id"]),
            "parent_config": config(data["parent"]),
            "values": self.wire.state(data["values"], self.shared),
            "metadata": self.loaded.get(data["id"], data["metadata"]),
            "next": data["next"],
            "tasks": [task(t) for t in data["tasks"]],
        }

    def debug(self, data: dict[str, Any]) -> dict[str, Any]:
        return {**data, "payload": self.decode("checkpoints" if data["type"] == "checkpoint" else "tasks", data["payload"])}


def shown(plan: dict[str, Any], event: tuple[tuple[str, ...], str, Any]) -> Iterator[Any]:
    """Print an event and give it the form Blood chose, as `_output` of LangGraph does."""
    ns, mode, data = event
    if mode in plan["prints"]:
        graph = [get_colored_text(f"[graph={ns}]", color="yellow")] if plan["shares"] and ns else []
        print(" ".join([get_bolded_text(f"[{mode}]"), *graph, repr(data)]))  # noqa: T201
    if mode not in plan["yields"]:
        return
    if plan["form"] == "part":
        part = {"type": mode, "ns": ns, "data": data}
        if mode == "values":
            part["interrupts"] = data.pop("__interrupt__", ()) if isinstance(data, dict) else ()
        yield part
        return
    parts = {"ns": ns, "mode": mode, "data": data}
    chosen = tuple(parts[name] for name in plan["form"])
    yield chosen[0] if len(chosen) == 1 else chosen


class Reader:
    """Runs `work` in a thread and hands its events on. Blood waits at a step's end until the caller asks for more."""

    def __init__(self) -> None:
        self.events: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self.failure: BaseException | None = None

    def pause(self, _params: Any, _next: Any) -> None:
        gate: queue.SimpleQueue[bool] = queue.SimpleQueue()
        self.events.put(gate)
        if not gate.get():
            raise ReaderLeftError

    def read(self, work: Callable[[], Any]) -> Iterator[Any]:
        def run() -> None:
            try:
                work()
            except BaseException as error:  # noqa: BLE001  # Raised again in the caller's thread.
                self.failure = error
            finally:
                self.events.put(END)

        thread = threading.Thread(target=contextvars.copy_context().run, args=(run,), daemon=True)
        thread.start()
        event = None
        try:
            while (event := self.events.get()) is not END:
                if isinstance(event, queue.SimpleQueue):
                    event.put(True)
                else:
                    yield event
        finally:
            while event is not END:
                if isinstance(event := self.events.get(), queue.SimpleQueue):
                    event.put(False)
            thread.join()
        if self.failure is not None:
            raise self.failure


class AsyncReader:
    """`Reader` for an event loop, with a task that is cancelled when the caller leaves. Unless `live`, events are held
    until the step they belong to is saved, so that this loses nothing."""

    def __init__(self, *, live: bool) -> None:
        self.live = live
        self.held: list[Any] = []
        self.arriving: collections.deque[Any] = collections.deque()
        self.events: asyncio.Queue[Any] = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.thread = threading.get_ident()

    def put(self, event: Any) -> None:
        if not self.live:
            self.held.append(event)
        elif threading.get_ident() == self.thread:
            self.arrive()
            self.events.put_nowait(event)
        else:
            self.arriving.append(event)
            if len(self.arriving) == 1:
                self.loop.call_soon_threadsafe(self.arrive)

    def arrive(self) -> None:
        """Take in what other threads put, all at once."""
        while self.arriving:
            self.events.put_nowait(self.arriving.popleft())

    def hand_over(self, last: Any) -> None:
        self.arrive()
        for event in (*self.held, last):
            self.events.put_nowait(event)
        self.held.clear()

    async def pause(self, _params: Any, _next: Any) -> None:
        gate = self.loop.create_future()
        self.hand_over(gate)
        await gate

    async def read(self, work: Any) -> AsyncIterator[Any]:
        task = asyncio.ensure_future(work)
        task.add_done_callback(lambda _task: self.hand_over(END))
        try:
            while (event := await self.events.get()) is not END:
                if isinstance(event, asyncio.Future):
                    event.set_result(None)
                else:
                    yield event
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task})
        await task
