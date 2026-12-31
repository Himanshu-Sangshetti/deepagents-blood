"""`deepagents.backends.langsmith`, with host callbacks for the LangSmith sandbox SDK."""

from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING, Any

from deepagents import _blood, _stubs
from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
    ReadResult,
    WriteResult,
    _decode_files,
    _encode_files,
)
from deepagents.backends.sandbox import MAX_BINARY_BYTES, MAX_OUTPUT_BYTES, TRUNCATION_MSG, BaseSandbox  # noqa: F401

if TYPE_CHECKING:
    from langsmith.sandbox import AsyncSandbox, AsyncSandboxes, Sandbox

logger = logging.getLogger(__name__)
_LOG = {"warning": lambda msg, _: logger.warning("%s", msg), "debug": lambda msg, _: logger.debug("%s", msg)}


def _run_result(result: Any) -> dict[str, Any]:
    return {"stdout": result.stdout, "stderr": result.stderr, "exit_code": result.exit_code}


class LangSmithSandbox(BaseSandbox):
    enable_capture_offload = True

    def __init__(self, sandbox: Sandbox) -> None:
        self._sandbox = sandbox
        self._async_sandbox: AsyncSandbox | None = None
        self._async_client: AsyncSandboxes | None = None

    @property
    def id(self) -> str:
        return self._sandbox.name

    def _sdk(self, op: str, **params: Any) -> Any:
        def preflight(path: str, _: Any) -> dict | None:
            result = self._write_preflight(path)
            return None if result is None else {"error": result.error, "path": result.path}

        def write(p: dict, _: Any) -> None:
            self._sandbox.write(p["path"], base64.b64decode(p["content"]))

        host = _blood.Host({
            **_LOG,
            "sdk.run": lambda p, _: _run_result(self._sandbox.run(p["command"], timeout=p["timeout"])),
            "sdk.read": lambda path, _: base64.b64encode(self._sandbox.read(path)).decode(),
            "sdk.write": write,
            "sdk.info": lambda message, _: logger.info("%s", message),
            "write_preflight": preflight,
        })
        return _blood.call(f"backends.langsmith.{op}", host=host, **params)

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return ExecuteResponse(**self._sdk("execute", command=command, timeout=timeout))

    def _aget_sandbox(self) -> AsyncSandbox:
        if self._async_sandbox is None:
            self._async_client = self._sandbox._client.to_async()  # noqa: SLF001
            self._async_sandbox = self._sandbox.to_async(client=self._async_client)
        return self._async_sandbox

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        async def run(p: dict, _: Any) -> dict[str, Any]:
            return _run_result(await self._aget_sandbox().run(p["command"], timeout=p["timeout"]))

        host = _blood.Host({**_LOG, "sdk.run": run})
        return ExecuteResponse(**await _blood.acall("backends.langsmith.execute", host=host, command=command, timeout=timeout))

    async def aclose(self) -> None:
        client = self._async_client
        self._async_sandbox = self._async_client = None
        if client is not None:
            await client.aclose()

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**self._sdk("write", file_path=file_path, content=content))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**self._sdk("read", file_path=file_path, offset=offset, limit=limit))

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return _decode_files(self._sdk("download_files", paths=paths))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(**reply) for reply in self._sdk("upload_files", files=_encode_files(files))]


__getattr__ = _stubs.attribute(__name__)
