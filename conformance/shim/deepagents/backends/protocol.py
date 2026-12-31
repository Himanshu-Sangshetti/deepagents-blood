"""Declarations of the backend interface and the types it exchanges, answered by Blood."""

from __future__ import annotations

import abc
import asyncio
import base64
import inspect
import logging
from dataclasses import dataclass
from functools import lru_cache, partial
from typing import Any, Final, Literal, NotRequired, Protocol, TypedDict, runtime_checkable

from deepagents import _blood, _stubs

logger = logging.getLogger(__name__)

DEFAULT_GREP_TIMEOUT: Final = 15
ASYNC_GREP_TIMEOUT: Final = (2 * DEFAULT_GREP_TIMEOUT) + 5
ASYNC_GLOB_TIMEOUT: Final = 30

FileOperationError = Literal["file_not_found", "permission_denied", "is_directory", "invalid_path"]
FILE_NOT_FOUND: Final = "file_not_found"
PERMISSION_DENIED: Final = "permission_denied"
IS_DIRECTORY: Final = "is_directory"
INVALID_PATH: Final = "invalid_path"


def _call(name: str, **params: Any) -> Any:
    return _blood.call(f"backends.protocol.{name}", **params)


@dataclass
class FileDownloadResponse:
    path: str
    content: bytes | None = None
    error: FileOperationError | str | None = None


@dataclass
class FileUploadResponse:
    path: str
    error: FileOperationError | str | None = None


class FileInfo(TypedDict):
    path: str
    is_dir: NotRequired[bool]
    size: NotRequired[int]
    modified_at: NotRequired[str]


class ContextLine(TypedDict):
    line: int
    text: str


class GrepMatch(TypedDict):
    path: str
    line: int
    text: str
    context_before: NotRequired[list[ContextLine]]
    context_after: NotRequired[list[ContextLine]]


class FileData(TypedDict):
    content: str
    encoding: str
    created_at: NotRequired[str]
    modified_at: NotRequired[str]


@dataclass
class ReadResult:
    error: str | None = None
    file_data: FileData | None = None
    total_lines: int | None = None
    start_line: int | None = None
    end_line: int | None = None
    next_offset: int | None = None
    no_lines_requested: bool = False

    def __post_init__(self) -> None:
        _call(
            "check_read_result",
            failed=self.error is not None,
            total_lines=self.total_lines,
            start_line=self.start_line,
            end_line=self.end_line,
            next_offset=self.next_offset,
            no_lines_requested=self.no_lines_requested,
        )


@dataclass
class WriteResult:
    error: str | None = None
    path: str | None = None


@dataclass
class EditResult:
    error: str | None = None
    path: str | None = None
    occurrences: int | None = None


@dataclass
class DeleteResult:
    error: str | None = None
    path: str | None = None


@dataclass
class LsResult:
    error: str | None = None
    entries: list[FileInfo] | None = None


@dataclass
class GrepResult:
    error: str | None = None
    matches: list[GrepMatch] | None = None
    truncated: bool = False


def _apply_grep_max_count(result: GrepResult, max_count: int | None) -> GrepResult:
    return GrepResult(**_call("apply_grep_max_count", **vars(result), max_count=max_count))


GlobTruncationReason = Literal["budget", "unreadable", "transport"]


@dataclass
class GlobResult:
    error: str | None = None
    matches: list[FileInfo] | None = None
    truncated: bool = False
    truncation_reason: GlobTruncationReason | None = None


def _encode_files(files: list[tuple[str, bytes]]) -> list[dict[str, str]]:
    return [{"path": path, "content": base64.b64encode(content).decode()} for path, content in files]


def _decode_files(replies: list[dict[str, Any]]) -> list[FileDownloadResponse]:
    return [
        FileDownloadResponse(
            path=reply["path"],
            content=None if reply["content"] is None else base64.b64decode(reply["content"]),
            error=reply["error"],
        )
        for reply in replies
    ]


@runtime_checkable
class BackendConsumer(Protocol):
    """Middleware that works on the agent's backend, which `create_deep_agent` gives it."""

    def bind_backend(self, backend: BackendProtocol) -> None:
        """Receive the agent's backend."""


class BackendProtocol(abc.ABC):  # noqa: B024
    def ls(self, path: str) -> LsResult:
        return LsResult(**_call("ls", path=path))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**_call("read", file_path=file_path, offset=offset, limit=limit))

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        ignore_case: bool = False,
    ) -> GrepResult:
        return GrepResult(
            **_call("grep", pattern=pattern, path=path, glob=glob, max_count=max_count, ignore_case=ignore_case)
        )

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**_call("glob", pattern=pattern, path=path))

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**_call("write", file_path=file_path, content=content))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(
            **_call("edit", file_path=file_path, old_string=old_string, new_string=new_string, replace_all=replace_all)
        )

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(**_call("delete", file_path=file_path))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(**reply) for reply in _call("upload_files", files=_encode_files(files))]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return _decode_files(_call("download_files", paths=paths))

    async def als(self, path: str) -> LsResult:
        return await asyncio.to_thread(self.ls, path)

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return await asyncio.to_thread(self.read, file_path, offset, limit)

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        ignore_case: bool = False,
    ) -> GrepResult:
        options = _grep_call_kwargs(type(self), "grep", max_count=max_count, ignore_case=ignore_case)
        search = partial(self.grep, pattern, path, glob, **options)
        try:
            result = await asyncio.wait_for(asyncio.to_thread(search), timeout=ASYNC_GREP_TIMEOUT)
        except TimeoutError:
            return GrepResult(**_call("grep_timed_out", seconds=str(ASYNC_GREP_TIMEOUT)))
        return _apply_grep_max_count(result, max_count)

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        return await asyncio.to_thread(self.glob, pattern, path)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        return await asyncio.to_thread(self.write, file_path, content)

    async def aedit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return await asyncio.to_thread(self.edit, file_path, old_string, new_string, replace_all)

    async def adelete(self, file_path: str) -> DeleteResult:
        return await asyncio.to_thread(self.delete, file_path)

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return await asyncio.to_thread(self.upload_files, files)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return await asyncio.to_thread(self.download_files, paths)


@dataclass
class ExecuteResponse:
    output: str
    exit_code: int | None = None
    truncated: bool = False


class ExecuteArtifact(TypedDict):
    """Machine-readable metadata attached to an `execute` tool result."""

    exit_code: NotRequired[int]
    truncated: NotRequired[bool]
    output_file: NotRequired[str]


@dataclass(frozen=True, slots=True)
class ExecuteOffloadResult:
    offloaded: bool
    response: ExecuteResponse
    preview_has_truncation_marker: bool = False


class SandboxBackendProtocol(BackendProtocol):
    @property
    def id(self) -> str:
        return _call("id")

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return ExecuteResponse(**_call("execute", command=command, timeout=timeout))

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:  # noqa: ASYNC109
        accepts = timeout is not None and execute_accepts_timeout(type(self))
        options = _call("execute_kwargs", timeout=timeout, accepts_timeout=accepts)
        return await asyncio.to_thread(self.execute, command, **options)


def _accepts(cls: type[BackendProtocol], method: str, keyword: str) -> bool:
    failure = None
    try:
        signature = inspect.signature(getattr(cls, method))
        parameters = [(name, parameter.kind.name) for name, parameter in signature.parameters.items()]
    except (AttributeError, ValueError, TypeError) as exc:
        failure, parameters = exc, None
    reply = _call("accepts", owner=cls.__qualname__, function=method, keyword=keyword, parameters=parameters)
    if reply["warning"]:
        logger.warning("%s", reply["warning"], exc_info=failure)
    return reply["accepts"]


@lru_cache(maxsize=256)
def _method_accepts_ignore_case(cls: type[BackendProtocol], method_name: Literal["grep", "agrep"]) -> bool:
    return _accepts(cls, method_name, "ignore_case")


@lru_cache(maxsize=256)
def _method_accepts_max_count(cls: type[BackendProtocol], method_name: Literal["grep", "agrep"]) -> bool:
    return _accepts(cls, method_name, "max_count")


@lru_cache(maxsize=128)
def execute_accepts_timeout(cls: type[SandboxBackendProtocol]) -> bool:
    return _accepts(cls, "execute", "timeout")


def _grep_call_kwargs(
    cls: type[BackendProtocol], method_name: Literal["grep", "agrep"], *, max_count: int | None, ignore_case: bool
) -> dict[str, Any]:
    return _call(
        "grep_call_kwargs",
        max_count=max_count,
        ignore_case=ignore_case,
        accepts_max_count=_method_accepts_max_count(cls, method_name),
        # Asked only when wanted: the answer for a backend without it comes with a warning.
        accepts_ignore_case=ignore_case and _method_accepts_ignore_case(cls, method_name),
    )


def _owner(cls: type, name: str) -> str:
    """The class that wrote the `name` an instance of `cls` uses."""
    method = getattr(cls, name)
    owner = next((c for c in cls.__mro__ if c is not object and vars(c).get(name) is method and c.__module__ == method.__module__), cls)
    return f"{owner.__module__}.{owner.__qualname__}"


def _supports_delete(backend: BackendProtocol) -> bool:
    return _call("supports_delete", owner=_owner(type(backend), "delete"))


__getattr__ = _stubs.attribute(__name__)
