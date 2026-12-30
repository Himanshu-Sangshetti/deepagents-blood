"""`deepagents.backends.state`, answered by Blood."""

from __future__ import annotations

import binascii
from typing import Any

from langgraph._internal._constants import CONFIG_KEY_READ, CONFIG_KEY_SEND
from langgraph.config import get_config

from deepagents import _blood, _stubs
from deepagents.backends.protocol import (
    BackendProtocol,
    DeleteResult,
    EditResult,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
    _decode_files,
    _encode_files,
)

_blood.raises(binascii.Error)


class StateBackend(BackendProtocol):
    def __init__(self) -> None:
        pass

    def _get_config(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The running graph's `configurable`, and how Blood says to reach the files in it."""
        try:
            configurable = get_config().get("configurable", {})
        except RuntimeError:
            configurable = None
        wired = configurable is not None and CONFIG_KEY_READ in configurable
        return configurable, _blood.call("backends.state.reach_state", in_graph=configurable is not None, wired=wired)

    def _read_files(self) -> dict[str, Any]:
        configurable, reach = self._get_config()
        return configurable[CONFIG_KEY_READ](reach["channel"], reach["fresh"]) or {}

    def _send_files_update(self, update: dict[str, Any]) -> None:
        configurable, reach = self._get_config()
        configurable[CONFIG_KEY_SEND]([(reach["channel"], update)])

    def _call(self, name: str, **arguments: Any) -> Any:
        reply = _blood.call(f"backends.state.{name}", files=self._read_files(), arguments=arguments)
        if reply["update"] is not None:
            self._send_files_update(reply["update"])
        return reply["result"]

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
            **self._call("grep", pattern=pattern, path=path, glob=glob, max_count=max_count, ignore_case=ignore_case)
        )

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**self._call("glob", pattern=pattern, path=path))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(**reply) for reply in self._call("upload_files", files=_encode_files(files))]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return _decode_files(self._call("download_files", paths=paths))


__getattr__ = _stubs.attribute(__name__)
