"""`deepagents.backends.local_shell`, answered by Blood. Commands run in the Blood process."""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import uuid
from contextvars import copy_context
from pathlib import Path
from typing import Any

from deepagents import _blood, _stubs
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import ExecuteResponse, SandboxBackendProtocol

_blood.raises(asyncio.CancelledError)  # type: ignore[arg-type]

DEFAULT_EXECUTE_TIMEOUT = 120
_ASYNC_CANCELLATION_GRACE_PERIOD = 1


class _Cancellation(threading.Event):
    """A cancellation event the Blood process can see: setting it creates a marker file Blood polls for."""

    def __init__(self) -> None:
        super().__init__()
        self.marker = Path(tempfile.gettempdir()) / f"deepagents-cancel-{uuid.uuid4().hex}"

    def set(self) -> None:
        self.marker.touch()
        super().set()

    def release(self) -> None:
        self.marker.unlink(missing_ok=True)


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
        made = _blood.call(
            "backends.local_shell.new",
            root_dir=str(root_dir or Path.cwd()),
            virtual_mode=virtual_mode,
            timeout=timeout,
            max_output_bytes=max_output_bytes,
            env=env,
            inherit_env=inherit_env,
            environ=dict(os.environ) if inherit_env else None,
        )
        self.cwd = Path(made["root_dir"])
        self.virtual_mode = made["virtual_mode"]
        self.max_file_size_bytes = made["max_file_size_bytes"]
        self._default_timeout = made["default_timeout"]
        self._max_output_bytes = made["max_output_bytes"]
        self._env = made["env"]
        self._sandbox_id = made["id"]

    @property
    def id(self) -> str:
        return self._sandbox_id

    def _backend(self) -> dict[str, Any]:
        return {
            "root_dir": str(self.cwd),
            "virtual_mode": self.virtual_mode,
            "max_file_size_bytes": self.max_file_size_bytes,
            "default_timeout": self._default_timeout,
            "max_output_bytes": self._max_output_bytes,
            "env": self._env,
            "id": self._sandbox_id,
        }

    def _run(self, command: str, timeout: int | None, cancellation_event: threading.Event | None) -> ExecuteResponse:
        marker = getattr(cancellation_event, "marker", None)
        reply = _blood.call(
            "backends.local_shell.execute",
            backend=self._backend(),
            command=command if isinstance(command, str) else None,
            timeout=timeout,
            cancelled=cancellation_event is not None and cancellation_event.is_set(),
            cancel_marker=None if marker is None else str(marker),
            encoding=_blood.text_encoding(),
        )
        return ExecuteResponse(**reply)

    def _execute_in_thread(
        self, command: str, timeout: int | None, cancellation_event: threading.Event, execution_started: threading.Event
    ) -> ExecuteResponse:
        execution_started.set()
        return self._run(command, timeout, cancellation_event)

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:  # noqa: ASYNC109
        if type(self).execute is not LocalShellBackend.execute:
            return await super().aexecute(command, timeout=timeout)

        cancellation_event = _Cancellation()
        execution_started = threading.Event()
        worker = asyncio.get_running_loop().run_in_executor(
            None, copy_context().run, self._execute_in_thread, command, timeout, cancellation_event, execution_started
        )
        try:
            await asyncio.wait({worker})
            return worker.result()
        except asyncio.CancelledError:
            cancellation_event.set()
            worker.add_done_callback(lambda _: cancellation_event.release())
            if not execution_started.is_set():
                worker.cancel()
            await asyncio.wait({worker}, timeout=_ASYNC_CANCELLATION_GRACE_PERIOD)
            raise

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return self._execute(command, timeout=timeout)

    def _execute(
        self, command: str, *, timeout: int | None, cancellation_event: threading.Event | None = None
    ) -> ExecuteResponse:
        return self._run(command, timeout, cancellation_event)


__getattr__ = _stubs.attribute(__name__)
