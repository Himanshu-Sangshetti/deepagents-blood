"""`deepagents.backends.filesystem`, answered by Blood."""

from __future__ import annotations

import asyncio
import base64
import functools
import shutil
from pathlib import Path
from typing import Any

from deepagents import _blood, _stubs
from deepagents.backends.protocol import (
    ASYNC_GREP_TIMEOUT,
    DEFAULT_GREP_TIMEOUT,
    BackendProtocol,
    DeleteResult,
    EditResult,
    FileDownloadResponse,
    FileOperationError,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import MAX_VIDEO_INPUT_BYTES
from deepagents.backends.protocol import FILE_NOT_FOUND, INVALID_PATH, IS_DIRECTORY, PERMISSION_DENIED  # noqa: F401

_DEFAULT_GLOB_TIMEOUT = 5
_RIPGREP_STDERR_CAPTURE_LIMIT = 500
_Found = dict[str, list[tuple[int, str]]]


@functools.cache
def _resolve_ripgrep_path() -> str | None:
    return shutil.which("rg")


def _by_file(reply: dict[str, Any]) -> _Found:
    found: _Found = {}
    for match in reply["matches"]:
        found.setdefault(match["path"], []).append((match["line"], match["text"]))
    return found


class FilesystemBackend(BackendProtocol):
    def __init__(
        self, root_dir: str | Path | None = None, virtual_mode: bool = True, max_file_size_mb: int = 10
    ) -> None:
        self.virtual_mode = virtual_mode
        self.max_file_size_bytes = max_file_size_mb * 1024 * 1024
        self.cwd = Path(_blood.call("backends.filesystem.root", root_dir=str(root_dir or Path.cwd())))

    def _call(self, name: str, **params: Any) -> Any:
        config = {
            "root_dir": str(self.cwd),
            "virtual_mode": self.virtual_mode,
            "max_file_size_bytes": self.max_file_size_bytes,
            "max_video_bytes": MAX_VIDEO_INPUT_BYTES,
            "glob_timeout": _DEFAULT_GLOB_TIMEOUT,
            "grep_timeout": DEFAULT_GREP_TIMEOUT,
        }
        return _blood.call(f"backends.filesystem.{name}", **config | params)

    def _resolve_path(self, key: str) -> Path:
        return Path(self._call("resolve_path", file_path=key))

    def _real_path(self, key: str) -> str:
        return self._call("real_path", file_path=key)

    def _to_virtual_path(self, path: Path) -> str:
        return self._call("to_virtual_path", file_path=str(path))

    def _display_path(self, path: Path) -> str:
        return self._call("display_path", file_path=str(path))

    def ls(self, path: str) -> LsResult:
        return LsResult(**self._call("ls", path=path))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**self._call("read", file_path=file_path, offset=offset, limit=limit))

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**self._call("write", file_path=file_path, content=content))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(
            **self._call(
                "edit", file_path=file_path, old_string=old_string, new_string=new_string, replace_all=replace_all
            )
        )

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(**self._call("delete", file_path=file_path))

    def _ripgrep(self) -> str | None:
        """Where ripgrep is, or None when a test has replaced `_ripgrep_search` to turn it off."""
        replaced = getattr(self._ripgrep_search, "__func__", None) is not _RIPGREP_SEARCH
        if replaced and self._ripgrep_search("", self.cwd, None) != (None, False):
            raise _blood.NotPortedError("a fake ripgrep result")
        return None if replaced else _resolve_ripgrep_path()

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
        ignore_case: bool = False,
    ) -> GrepResult:
        return GrepResult(
            **self._call(
                "grep",
                pattern=pattern,
                path=path,
                glob=glob,
                max_count=max_count,
                context_lines=context_lines,
                ignore_case=ignore_case,
                ripgrep=self._ripgrep(),
            )
        )

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
        ignore_case: bool = False,
    ) -> GrepResult:
        if not _blood.call("backends.filesystem.wants_context", context_lines=context_lines):
            return await super().agrep(pattern, path, glob, max_count=max_count, ignore_case=ignore_case)
        search = functools.partial(
            self.grep, pattern, path, glob, max_count=max_count, context_lines=context_lines, ignore_case=ignore_case
        )
        try:
            return await asyncio.wait_for(asyncio.to_thread(search), timeout=ASYNC_GREP_TIMEOUT)
        except TimeoutError:
            return GrepResult(**_blood.call("backends.protocol.grep_timed_out", seconds=str(ASYNC_GREP_TIMEOUT)))

    def _ripgrep_search(
        self,
        pattern: str,
        base_full: Path,
        include_glob: str | None,
        max_count: int | None = None,
        *,
        ignore_case: bool = False,
    ) -> tuple[_Found | None, bool]:
        reply = self._call(
            "ripgrep_search",
            pattern=pattern,
            base=str(base_full),
            glob=include_glob,
            max_count=max_count,
            ignore_case=ignore_case,
            ripgrep=_resolve_ripgrep_path(),
        )
        return (None, False) if reply is None else (_by_file(reply), reply["truncated"])

    @staticmethod
    def _ripgrep_only_skipped_paths(stderr: str, search_path: str) -> bool:
        return _blood.call("backends.filesystem.only_skipped_paths", stderr=stderr, search_path=search_path)

    def _python_search(
        self,
        pattern: str,
        base_full: Path,
        include_glob: str | None,
        *,
        max_count: int | None = None,
        timeout: float = DEFAULT_GREP_TIMEOUT,
        ignore_case: bool = False,
    ) -> tuple[_Found, bool, str | None]:
        reply = self._call(
            "builtin_search",
            pattern=pattern,
            base=str(base_full),
            glob=include_glob,
            max_count=max_count,
            ignore_case=ignore_case,
            grep_timeout=timeout,
        )
        return _by_file(reply), reply["truncated"], reply["error"]

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**self._call("glob", pattern=pattern, path=path))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [
            FileUploadResponse(
                path=path, error=self._call("upload", file_path=path, content=base64.b64encode(content).decode())
            )
            for path, content in files
        ]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        replies = [(path, self._call("download", file_path=path)) for path in paths]
        return [
            FileDownloadResponse(
                path=path,
                content=base64.b64decode(reply["content"]) if "content" in reply else None,
                error=reply.get("error"),
            )
            for path, reply in replies
        ]


_RIPGREP_SEARCH = FilesystemBackend._ripgrep_search


def _describe(exc: BaseException) -> dict[str, Any]:
    return {
        "types": [cls.__name__ for cls in type(exc).__mro__],
        "errno": getattr(exc, "errno", None),
        "winerror": getattr(exc, "winerror", None),
    }


def _map_exception_to_standard_error(exc: Exception) -> FileOperationError | None:
    return _blood.call(
        "backends.protocol.map_exception_to_standard_error",
        exception=_describe(exc),
        chained=[_describe(e) for e in (exc.__cause__, exc.__context__) if e is not None],
    )

__getattr__ = _stubs.attribute(__name__)
