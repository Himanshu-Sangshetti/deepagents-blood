"""A Python backend and Python messages, as `middleware.filesystem.*` in Blood reaches them."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextvars
import inspect
import threading
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from langchain_core.messages import BaseMessage
from langgraph.errors import GraphBubbleUp

import deepagents._agent as _agent
from deepagents import _blood
from deepagents.backends.composite import CompositeBackend
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.local_shell import LocalShellBackend
from deepagents.backends.protocol import (
    SandboxBackendProtocol,
    _encode_files,
    _grep_call_kwargs,
    _method_accepts_ignore_case,
    _supports_delete,
    execute_accepts_timeout,
)
from deepagents.backends.sandbox import BaseSandbox
from deepagents.backends.state import StateBackend

GLOB_WORKERS = 4


def describe(backend: Any) -> dict[str, Any]:
    """The facts about a backend that Blood decides by."""
    facts = {
        "kind": "virtual",
        "in_state": isinstance(backend, StateBackend),
        "executes": isinstance(backend, SandboxBackendProtocol),
        "local_shell": isinstance(backend, LocalShellBackend),
        "captures": isinstance(backend, BaseSandbox),
        "deletes": hasattr(type(backend), "delete") and _supports_delete(backend),
        "ignores_case": _method_accepts_ignore_case(type(backend), "grep"),
    }
    if isinstance(backend, CompositeBackend):
        facts |= {
            "kind": "composite",
            "artifacts_root": backend.artifacts_root,
            "default": describe(backend.default),
            "routes": [{"prefix": prefix, "backend": describe(b)} for prefix, b in backend.sorted_routes],
        }
    elif isinstance(backend, FilesystemBackend):
        facts |= {"kind": "disk", "root_dir": str(backend.cwd), "virtual_mode": backend.virtual_mode}
    return facts


def answering(host: _blood.Host, call: Callable[[Any], Any], dump: Callable[[Any], Any], *kinds: type[Exception]) -> Callable[..., Any]:
    """An operation that tells Blood which of `kinds` an exception is, where its own class may be a subclass."""

    def raised(error: Exception) -> dict[str, Any]:
        kind = next((k for k in kinds if isinstance(error, k)), None)
        if kind is None or isinstance(error, _blood.NotPortedError):
            raise error
        return {"raised": {**host.failure(error)["error"], "type": kind.__name__}}

    async def wait(value: Any) -> Any:
        try:
            return dump(await value)
        except Exception as error:  # noqa: BLE001
            return raised(error)

    def operation(params: Any, _next: Any) -> Any:
        try:
            value = call(params)
            return wait(value) if inspect.isawaitable(value) else dump(value)
        except Exception as error:  # noqa: BLE001
            return raised(error)

    return operation


class GlobPool:
    """Threads for sync globs. One past its time cannot be stopped, so it keeps its slot until it returns."""

    def __init__(self) -> None:
        self.executor = concurrent.futures.ThreadPoolExecutor(GLOB_WORKERS, thread_name_prefix="deepagents-glob")
        self.slots = threading.BoundedSemaphore(GLOB_WORKERS)

    def run(self, glob: Callable[[], Any], seconds: float) -> Any:
        if not self.slots.acquire(blocking=False):
            return "busy"
        context = contextvars.copy_context()

        def job() -> Any:
            try:
                return context.run(glob)
            finally:
                self.slots.release()

        try:
            future = self.executor.submit(job)
        except Exception:
            self.slots.release()
            raise
        done, _ = concurrent.futures.wait([future], timeout=seconds)
        if not done:
            if future.cancel():
                self.slots.release()
            return "timed_out"
        return asdict(future.result())


async def _glob_task(pending: Any, seconds: float) -> Any:
    task = asyncio.ensure_future(pending)
    done, _ = await asyncio.wait({task}, timeout=seconds)
    if not done:
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        task.cancel()
        return "timed_out"
    return asdict(task.result())


def _downloads(replies: Any) -> list[dict[str, Any]]:
    return [
        {"path": r.path, "error": r.error, "content": None if r.content is None else _encode_files([(r.path, r.content)])[0]["content"]}
        for r in replies
    ]


def operations(host: _blood.Host, backend: Any, pool: GlobPool, *, is_async: bool) -> dict[str, Callable[..., Any]]:
    def method(name: str, target: Any = backend) -> Callable[..., Any]:
        return getattr(target, f"a{name}" if is_async else name)

    def grep(p: dict[str, Any]) -> Any:
        options = _grep_call_kwargs(
            type(backend), "agrep" if is_async else "grep", max_count=p["max_count"], ignore_case=p["ignore_case"]
        )
        return method("grep")(p["pattern"], path=p["path"], glob=p["glob"], **options)

    def glob_within(p: dict[str, Any]) -> Any:
        if is_async:
            return _glob_task(backend.aglob(p["pattern"], path=p["path"]), p["seconds"])
        return pool.run(lambda: backend.glob(p["pattern"], path=p["path"]), p["seconds"])

    def execute(p: dict[str, Any]) -> Any:
        return method("execute")(p["command"], **({} if p["timeout"] is None else {"timeout": p["timeout"]}))

    def capture(p: dict[str, Any]) -> Any:
        sandbox = backend.default if isinstance(backend, CompositeBackend) else backend
        return method("execute_with_offload", sandbox)(p["command"], p["path"], max_inline_bytes=p["budget"], timeout=p["timeout"])

    calls: dict[str, tuple[Callable[[dict[str, Any]], Any], Callable[[Any], Any]]] = {
        "ls": (lambda p: method("ls")(p["path"]), asdict),
        "read": (lambda p: method("read")(p["file_path"], offset=p["offset"], limit=p["limit"]), asdict),
        "write": (lambda p: method("write")(p["file_path"], p["content"]), asdict),
        "edit": (
            lambda p: method("edit")(p["file_path"], p["old_string"], p["new_string"], replace_all=p["replace_all"]),
            asdict,
        ),
        "delete": (lambda p: method("delete")(p["file_path"]), asdict),
        "grep": (grep, asdict),
        "glob_within": (glob_within, lambda reply: reply),
        "accepts_timeout": (lambda _p: execute_accepts_timeout(type(backend)), bool),
        "execute": (execute, asdict),
        "capture": (capture, asdict),
        "upload_files": (
            lambda p: method("upload_files")([(f["path"], base64.b64decode(f["content"])) for f in p["files"]]),
            lambda replies: [asdict(r) for r in replies],
        ),
        "download_files": (lambda p: method("download_files")(p["paths"]), _downloads),
    }
    return {
        f"backend.{name}": answering(host, call, dump, GraphBubbleUp, NotImplementedError, ValueError)
        for name, (call, dump) in calls.items()
    }


def made(raw: dict[str, Any]) -> BaseMessage:
    """A message Blood wrote. One without an id gets LangChain's own, as when Python makes it."""
    message = _agent.load_message(raw)
    return message if message.id is not None else type(message)(**message.model_dump(exclude={"id"}))


class Held:
    """Messages that cross to Blood and come back: one that did not change comes back as the same object."""

    FIELDS = ("content", "id", "additional_kwargs")
    KEYS = (*FIELDS, "type", "name", "tool_calls", "invalid_tool_calls", "tool_call_id", "status")

    def __init__(self) -> None:
        self.wire = _agent.Wire(_blood.Host())
        self.objects: list[tuple[BaseMessage, dict[str, Any]]] = []

    def put(self, message: BaseMessage) -> dict[str, Any]:
        dumped = self.wire.dump(message)
        sent = {k: dumped[k] for k in self.KEYS if k in dumped} | {"__host__": len(self.objects)}
        self.objects.append((message, sent))
        return sent

    def put_all(self, messages: Any) -> list[dict[str, Any]]:
        return [self.put(m) for m in messages]

    def get(self, raw: dict[str, Any]) -> BaseMessage:
        if "__host__" not in raw:
            return made(self.wire.decode(raw))
        message, sent = self.objects[raw["__host__"]]
        changed = {k: self.wire.decode(raw.get(k)) for k in self.FIELDS if (raw.get(k) or None) != (sent.get(k) or None)}
        return message.model_copy(update=changed) if changed else message

    def get_all(self, raw: list[dict[str, Any]]) -> list[BaseMessage]:
        return [self.get(m) for m in raw]
