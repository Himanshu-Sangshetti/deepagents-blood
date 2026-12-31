"""`deepagents.backends.local_shell`, answered by Blood. Commands run in the Blood process."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import threading
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, Any

from deepagents import _blood, _stubs
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import ExecuteResponse, SandboxBackendProtocol

if TYPE_CHECKING:
    from collections.abc import Callable

_blood.raises(asyncio.CancelledError)


@_blood.raises
class _CommandCancelled(BaseException):
    """Signal cancellation without converting it into a command error response."""


DEFAULT_EXECUTE_TIMEOUT = 120
_ASYNC_CANCELLATION_GRACE_PERIOD = 1


_BACKGROUND_WORKERS: set[asyncio.Future[ExecuteResponse]] = set()


async def _wait_for_worker_shutdown(worker: asyncio.Future[ExecuteResponse]) -> None:
    """Wait up to the grace period, however often the caller is cancelled again."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _ASYNC_CANCELLATION_GRACE_PERIOD
    while not worker.done() and (remaining := deadline - loop.time()) > 0:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait({worker}, timeout=remaining)


def _finished(worker: asyncio.Future[ExecuteResponse]) -> None:
    """Let go of a worker whose caller was cancelled, and take its exception so asyncio does not report it."""
    _BACKGROUND_WORKERS.discard(worker)
    if not worker.cancelled():
        worker.exception()


def _number(value: Any) -> Any:
    """A number for Blood, or the name of what it is instead."""
    if isinstance(value, float) and not math.isfinite(value):
        return {"float": repr(value)}
    return value if value is None or isinstance(value, (int, float)) else {"type": type(value).__name__}


def _os_text(value: Any) -> Any:
    return os.fsdecode(value) if isinstance(value, (str, bytes, os.PathLike)) else {"type": type(value).__name__}


def _from_blood(env: Any, host: _blood.Host) -> Any:
    """The object Blood was told of, or a new `dict` of its pairs."""

    def own(value: Any) -> Any:
        return host.kept(value) if isinstance(value, dict) else value

    return own(env) if isinstance(env, dict) else {own(name): own(value) for name, value in env}


def _pairs(env: Any, convert: Callable[[Any], Any]) -> Any:
    if env is None:
        return None
    if not hasattr(env, "items"):
        return {"type": type(env).__name__}
    return [[convert(name), convert(value)] for name, value in env.items()]


class LocalShellBackend(FilesystemBackend, SandboxBackendProtocol):
    def __init__(
        self,
        root_dir: str | Path | None = None,
        *,
        virtual_mode: bool = True,
        timeout: int = DEFAULT_EXECUTE_TIMEOUT,
        max_output_bytes: int = 100_000,
        env: dict[str, str] | None = None,
        inherit_env: bool = False,
    ) -> None:
        host = _blood.Host()
        made = _blood.call(
            "backends.local_shell.new",
            host=host,
            root_dir=str(root_dir or Path.cwd()),
            virtual_mode=virtual_mode,
            timeout=_number(timeout),
            env=_pairs(env, lambda value: value if isinstance(value, str) else host.keep(value)),
            env_object=host.keep(env),
            inherit_env=bool(inherit_env),
            environ=_pairs(os.environ, _blood._well_formed) if inherit_env else None,
        )
        self.cwd = Path(made["root_dir"])
        self.virtual_mode = made["virtual_mode"]
        self.max_file_size_bytes = made["max_file_size_bytes"]
        self._default_timeout = timeout
        self._max_output_bytes = max_output_bytes
        self._env = _from_blood(made["env"], host)
        self._sandbox_id = made["id"]

    @property
    def id(self) -> str:
        return self._sandbox_id

    def _backend(self) -> dict[str, Any]:
        return {
            "root_dir": str(self.cwd),
            "virtual_mode": self.virtual_mode,
            "max_file_size_bytes": self.max_file_size_bytes,
            "default_timeout": _number(self._default_timeout),
            "max_output_bytes": _number(self._max_output_bytes),
            "env": _pairs(self._env, _os_text),
            "id": self._sandbox_id,
        }

    def _run(self, method: str, command: str, timeout: int | None, event: threading.Event | None) -> ExecuteResponse:
        reply = _blood.call(
            f"backends.local_shell.{method}",
            host=_blood.Host({"cancelled": lambda _params, _next: event.is_set()}) if event else None,
            cancellable=event is not None,
            backend=self._backend(),
            command=command if isinstance(command, str) else None,
            timeout=_number(timeout),
            encoding=_blood.text_encoding(),
        )
        return ExecuteResponse(**reply)

    def _execute_in_thread(
        self, command: str, timeout: int | None, cancellation_event: threading.Event, execution_started: threading.Event
    ) -> ExecuteResponse:
        execution_started.set()
        return self._run("execute_in_thread", command, timeout, cancellation_event)

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:  # noqa: ASYNC109
        if type(self).execute is not LocalShellBackend.execute:
            return await super().aexecute(command, timeout=timeout)

        cancellation_event = threading.Event()
        execution_started = threading.Event()
        worker = asyncio.get_running_loop().run_in_executor(
            None, copy_context().run, self._execute_in_thread, command, timeout, cancellation_event, execution_started
        )
        try:
            await asyncio.wait({worker})
            return worker.result()
        except asyncio.CancelledError:
            cancellation_event.set()
            _BACKGROUND_WORKERS.add(worker)
            worker.add_done_callback(_finished)
            if not execution_started.is_set():
                worker.cancel()
            await _wait_for_worker_shutdown(worker)
            raise

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return self._execute(command, timeout=timeout)

    def _execute(
        self, command: str, *, timeout: int | None, cancellation_event: threading.Event | None = None
    ) -> ExecuteResponse:
        return self._run("execute", command, timeout, cancellation_event)


__all__ = ["DEFAULT_EXECUTE_TIMEOUT", "LocalShellBackend"]

__getattr__ = _stubs.attribute(__name__)
