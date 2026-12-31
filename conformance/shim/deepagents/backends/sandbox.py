"""BaseSandbox declarations and transport bindings for the Blood SDK."""

from __future__ import annotations

import asyncio
import base64
import logging
from abc import abstractmethod
from typing import Any

from deepagents import _blood, _stubs
from deepagents.backends.protocol import (
    ASYNC_GLOB_TIMEOUT,
    ASYNC_GREP_TIMEOUT,
    DeleteResult,
    EditResult,
    ExecuteOffloadResult,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    SandboxBackendProtocol,
    WriteResult,
    execute_accepts_timeout,
)

logger = logging.getLogger(__name__)
_LOG = {"warning": lambda msg, _: logger.warning("%s", msg), "debug": lambda msg, _: logger.debug("%s", msg)}


def _call(op: str, **params: Any) -> Any:
    return _blood.call(f"backends.sandbox.{op}", host=_blood.Host(_LOG), **params)


class _Command(str):
    def format(self, **kwargs: Any) -> str:
        return _call("format", template=self, args=[(k, str(v)) for k, v in kwargs.items()])


from deepagents.backends.utils import EMPTY_OLD_STRING_ERROR, TRUNCATION_MARKER_TEMPLATE  # noqa: E402, F401

_const = _call("constants")
_READ_COMMAND_TEMPLATE = _Command(_const["_READ_COMMAND_TEMPLATE"])
_WRITE_CHECK_TEMPLATE = _Command(_const["_WRITE_CHECK_TEMPLATE"])
_EDIT_COMMAND_TEMPLATE = _Command(_const["_EDIT_COMMAND_TEMPLATE"])
_EDIT_TMPFILE_TEMPLATE = _Command(_const["_EDIT_TMPFILE_TEMPLATE"])
_GLOB_COMMAND_TEMPLATE = _Command(_const["_GLOB_COMMAND_TEMPLATE"])
_GREP_PATH_GLOB_TEMPLATE = _Command(_const["_GREP_PATH_GLOB_TEMPLATE"])
_EDIT_INLINE_MAX_BYTES = _const["_EDIT_INLINE_MAX_BYTES"]
_EXECUTE_CAPTURE_HEAD_BYTES = _const["_EXECUTE_CAPTURE_HEAD_BYTES"]
_EXECUTE_CAPTURE_TAIL_BYTES = _const["_EXECUTE_CAPTURE_TAIL_BYTES"]
_EXECUTE_CAPTURE_HEAD_LINES = _const["_EXECUTE_CAPTURE_HEAD_LINES"]
_EXECUTE_CAPTURE_TAIL_LINES = _const["_EXECUTE_CAPTURE_TAIL_LINES"]
_EXECUTE_CAPTURE_MAX_BYTES = _const["_EXECUTE_CAPTURE_MAX_BYTES"]
_EXECUTE_CAPTURE_SENTINEL = _const["_EXECUTE_CAPTURE_SENTINEL"]
_EXECUTE_CAPTURE_CLIP_NOTICE = _const["_EXECUTE_CAPTURE_CLIP_NOTICE"]
_EXECUTE_CAPTURE_CLIP_NOTICE_CAPPED = _const["_EXECUTE_CAPTURE_CLIP_NOTICE_CAPPED"]
_EXECUTE_CAPTURE_EXCERPT_CLIP_NOTICE = _const["_EXECUTE_CAPTURE_EXCERPT_CLIP_NOTICE"]
MAX_BINARY_BYTES = _const["MAX_BINARY_BYTES"]
MAX_OUTPUT_BYTES = _const["MAX_OUTPUT_BYTES"]
TRUNCATION_MSG = _const["TRUNCATION_MSG"]


def _build_read_cmd(file_path: str, offset: int, limit: int) -> str:
    return _call("build_read_cmd", **locals())


def _parse_read_output(output: str, file_path: str) -> ReadResult:
    return ReadResult(**_call("parse_read_output", **locals()))


def _build_grep_cmd(
    pattern: str, path: str | None, glob: str | None, max_count: int | None = None,
    *, exclude_dirs: tuple[str, ...] = (), ignore_case: bool = False,
) -> str:
    return _call("build_grep_cmd", **locals())


def _response(r: ExecuteResponse) -> dict[str, Any]:
    return {"output": r.output, "exit_code": r.exit_code, "truncated": r.truncated}


def _parse_grep_output(result: ExecuteResponse, path: str | None, max_count: int | None = None) -> GrepResult:
    return GrepResult(**_call("parse_grep_output", result=_response(result), path=path, max_count=max_count))


def _parse_glob_output(result: ExecuteResponse, search_path: str) -> GlobResult:
    return GlobResult(**_call("parse_glob_output", result=_response(result), search_path=search_path))


def _build_glob_cmd(pattern: str, search_path: str) -> str:
    return _call("build_glob_cmd", **locals())


def _glob_search_root(path: str | None) -> str:
    return _call("glob_search_root", path=path)


def _map_edit_error(error: str, file_path: str, old_string: str) -> EditResult:
    return EditResult(**_call("map_edit_error", **locals()))


def _check_preflight_result(result: ExecuteResponse, file_path: str) -> WriteResult | None:
    data = _call("check_preflight_result", result=_response(result), file_path=file_path)
    return None if data is None else WriteResult(**data)


def _build_capture_execute_cmd(
    command: str, capture_path: str, *, inline_budget: int, max_capture_bytes: int | None = None,
) -> str:
    return _call("build_capture_execute_cmd", capture_limit=_EXECUTE_CAPTURE_MAX_BYTES, **locals())


def _offload(data: dict[str, Any], own: ExecuteResponse) -> ExecuteOffloadResult:
    """`own` is what the sandbox returned; Blood answers null for it when it changed nothing."""
    parsed = data.pop("response")
    return ExecuteOffloadResult(response=own if parsed is None else ExecuteResponse(**parsed), **data)


def _parse_capture_execute_output(response: ExecuteResponse) -> ExecuteOffloadResult:
    return _offload(_call("parse_capture_execute_output", response=_response(response)), response)


def _files(items: list[dict]) -> list[tuple[str, bytes]]:
    return [(item["path"], base64.b64decode(item["content"])) for item in items]


def _uploads(items: list[FileUploadResponse]) -> list[dict]:
    return [{"path": r.path, "error": r.error} for r in items]


def _preflight(r: WriteResult | None) -> dict | None:
    return None if r is None else {"error": r.error, "path": r.path}


def _downloads(items: list[FileDownloadResponse]) -> list[dict]:
    return [
        dict(path=r.path, error=r.error, content=None if r.content is None else base64.b64encode(r.content).decode())
        for r in items
    ]


class BaseSandbox(SandboxBackendProtocol):
    grep_exclude_dirs: tuple[str, ...] = (".git",)
    enable_capture_offload: bool = False

    @property
    @abstractmethod
    def id(self) -> str: ...

    @abstractmethod
    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse: ...

    @abstractmethod
    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]: ...

    @abstractmethod
    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]: ...

    def _invoke(self, op: str, *, responses: list | None = None, **params: Any) -> Any:
        """Run one operation. `responses` collects what `execute` returned, as the objects they are."""

        def execute(p, _):
            response = self.execute(p["command"], **p["options"])
            if responses is not None:
                responses.append(response)
            return _response(response)

        host = _blood.Host({
            **_LOG,
            "id": lambda p, _: self.id,
            "execute": execute,
            "write_preflight": lambda p, _: _preflight(self._write_preflight(p)),
            "upload": lambda p, _: _uploads(self.upload_files(_files(p))),
            "download": lambda p, _: _downloads(self.download_files(p)),
        })
        return _blood.call(f"backends.sandbox.{op}", host=host, **params)

    async def _ainvoke(self, op: str, *, responses: list | None = None, **params: Any) -> Any:
        async def execute(p, _):
            running = self.aexecute(p["command"], **p["options"])
            if p["deadline"] is None:
                response = await running
            else:
                try:
                    response = await asyncio.wait_for(running, timeout=p["deadline"])
                except TimeoutError:
                    return None
            if responses is not None:
                responses.append(response)
            return _response(response)

        async def write_preflight(p, _):
            return _preflight(await self._awrite_preflight(p))

        async def upload(p, _):
            return _uploads(await self.aupload_files(_files(p)))

        async def download(p, _):
            return _downloads(await self.adownload_files(p))

        host = _blood.Host({
            **_LOG, "id": lambda p, _: self.id, "execute": execute, "write_preflight": write_preflight,
            "upload": upload, "download": download,
        })
        return await _blood.acall(
            f"backends.sandbox.{op}", host=host, glob_timeout=ASYNC_GLOB_TIMEOUT, grep_timeout=ASYNC_GREP_TIMEOUT, **params
        )

    def ls(self, path: str) -> LsResult:
        return LsResult(**self._invoke("ls", path=path))

    async def als(self, path: str) -> LsResult:
        return LsResult(**await self._ainvoke("ls", path=path))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**self._invoke("read", file_path=file_path, offset=offset, limit=limit))

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**await self._ainvoke("read", file_path=file_path, offset=offset, limit=limit))

    def _write_preflight(self, file_path: str) -> WriteResult | None:
        data = self._invoke("write_preflight", file_path=file_path)
        return None if data is None else WriteResult(**data)

    async def _awrite_preflight(self, file_path: str) -> WriteResult | None:
        data = await self._ainvoke("write_preflight", file_path=file_path)
        return None if data is None else WriteResult(**data)

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**self._invoke("write", file_path=file_path, content=content))

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**await self._ainvoke("write", file_path=file_path, content=content))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(**self._invoke("edit", file_path=file_path, old_string=old_string, new_string=new_string, replace_all=replace_all))

    async def aedit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(**await self._ainvoke("edit", file_path=file_path, old_string=old_string, new_string=new_string, replace_all=replace_all))

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(**self._invoke("delete", file_path=file_path))

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None, *, max_count: int | None = None, ignore_case: bool = False) -> GrepResult:
        return GrepResult(**self._invoke("grep", pattern=pattern, path=path, glob=glob, max_count=max_count, ignore_case=ignore_case, exclude_dirs=self.grep_exclude_dirs))

    async def agrep(self, pattern: str, path: str | None = None, glob: str | None = None, *, max_count: int | None = None, ignore_case: bool = False) -> GrepResult:
        return GrepResult(**await self._ainvoke("grep", pattern=pattern, path=path, glob=glob, max_count=max_count, ignore_case=ignore_case, exclude_dirs=self.grep_exclude_dirs))

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**self._invoke("glob", pattern=pattern, path=path))

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**await self._ainvoke("glob", pattern=pattern, path=path))

    def execute_with_offload(
        self, command: str, capture_path: str, *, max_inline_bytes: int, max_capture_bytes: int | None = None, timeout: int | None = None,
    ) -> ExecuteOffloadResult:
        responses: list[ExecuteResponse] = []
        return _offload(self._invoke(
            "execute_with_offload", responses=responses, command=command, capture_path=capture_path, max_inline_bytes=max_inline_bytes,
            max_capture_bytes=max_capture_bytes, capture_limit=_EXECUTE_CAPTURE_MAX_BYTES, timeout=timeout, enabled=self.enable_capture_offload,
            accepts_timeout=timeout is not None and execute_accepts_timeout(type(self)),
        ), *responses)

    async def aexecute_with_offload(
        self, command: str, capture_path: str, *, max_inline_bytes: int, max_capture_bytes: int | None = None, timeout: int | None = None,
    ) -> ExecuteOffloadResult:
        responses: list[ExecuteResponse] = []
        return _offload(await self._ainvoke(
            "execute_with_offload", responses=responses, command=command, capture_path=capture_path, max_inline_bytes=max_inline_bytes,
            max_capture_bytes=max_capture_bytes, capture_limit=_EXECUTE_CAPTURE_MAX_BYTES, timeout=timeout, enabled=self.enable_capture_offload,
            accepts_timeout=timeout is not None and execute_accepts_timeout(type(self)),
        ), *responses)


__getattr__ = _stubs.attribute(__name__)
