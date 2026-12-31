"""`deepagents.backends.utils`, answered by Blood."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, Final, Literal

from deepagents import _blood, _stubs
from deepagents.backends.protocol import FileData, FileInfo, GrepMatch, GrepResult, ReadResult  # noqa: F401

EMPTY_CONTENT_WARNING = "System reminder: File exists but has empty contents"
EMPTY_OLD_STRING_ERROR = "Error: old_string cannot be empty. Provide the exact text to replace."
MAX_VIDEO_INPUT_BYTES: Final = 1024 * 1024 * 1024
TRUNCATION_MARKER_TEMPLATE: Final = "... [{omitted_lines} lines truncated] ..."
TRUNCATION_GUIDANCE = "... [results truncated, try being more specific with your parameters]"
MAX_LINE_LENGTH = 5000
TOOL_RESULT_TOKEN_LIMIT = 20000

FileType = Literal["text", "image", "audio", "video", "file"]
_OutputMode = Literal["files_with_matches", "content", "count"]


@_blood.raises
class InvalidGlobPatternError(ValueError):
    pass


def _call(name: str, **params: Any) -> Any:
    return _blood.call(f"backends.utils.{name}", **params)


def compile_grep_include_glob(pattern: str) -> Callable[[str], bool]:
    _call("glob_match", pattern=pattern, paths=[])
    return lambda rel_path: _call("glob_match", pattern=pattern, paths=[rel_path])[0]


def _glob_can_match_in_hidden_dir(pattern: str) -> bool:
    return _call("glob_can_match_in_hidden_dir", pattern=pattern)


def normalize_read_bounds(offset: int, limit: int) -> tuple[int, int]:
    return tuple(_call("normalize_read_bounds", offset=int(offset), limit=int(limit)))


def build_grep_results_dict(matches: list[GrepMatch]) -> dict[str, list[tuple[int, str]]]:
    grouped = _call("build_grep_results_dict", matches=matches)
    return {path: [tuple(line) for line in lines] for path, lines in grouped}


def sanitize_tool_call_id(tool_call_id: str) -> str:
    return _call("sanitize_tool_call_id", tool_call_id=tool_call_id)


def format_content_with_line_numbers(content: str | list[str], start_line: int = 1) -> str:
    return _call("format_content_with_line_numbers", content=content, start_line=start_line)


def _format_source_block(content: str | list[str]) -> str:
    return _call("format_source_block", content=content)


def check_empty_content(content: str) -> str | None:
    return _call("check_empty_content", content=content)


def _get_file_type(path: str) -> FileType:
    return _call("get_file_type", path=path)


class _ExtensionMap(Mapping[str, FileType]):
    def _table(self) -> dict[str, FileType]:
        return _call("extension_to_file_type")

    def __getitem__(self, key: str) -> FileType:
        return self._table()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._table())

    def __len__(self) -> int:
        return len(self._table())


_EXTENSION_TO_FILE_TYPE: Mapping[str, FileType] = _ExtensionMap()


def _get_backend_read_file_type(path: str) -> FileType:
    return _call("get_backend_read_file_type", path=path)


def file_data_to_string(file_data: FileData) -> str:
    return _call("file_data_to_string", file_data=file_data)


def create_file_data(content: str, created_at: str | None = None, encoding: str = "utf-8") -> FileData:
    return _call("create_file_data", content=content, created_at=created_at, encoding=encoding)


def update_file_data(file_data: FileData, content: str) -> FileData:
    return _call("update_file_data", file_data=file_data, content=content)


def slice_read_response(file_data: FileData, offset: int, limit: int) -> ReadResult:
    return ReadResult(**_call("slice_read_response", file_data=file_data, offset=offset, limit=limit))


def perform_string_replacement(
    content: str, old_string: str, new_string: str, replace_all: bool = False
) -> tuple[str, int] | str:
    result = _call(
        "perform_string_replacement",
        content=content,
        old_string=old_string,
        new_string=new_string,
        replace_all=replace_all,
    )
    return result if isinstance(result, str) else tuple(result)


def truncate_if_too_long(result: list[str] | str) -> list[str] | str:
    return _call("truncate_if_too_long", result=result)


def _glob_anchor(pattern: str) -> str:
    return _call("glob_anchor", pattern=pattern)


def _paths_overlap(call_path: str, rule_anchor: str) -> bool:
    return _call("paths_overlap", call_path=call_path, rule_anchor=rule_anchor)


def to_posix_path(path: str) -> str:
    return _call("to_posix_path", path=path)


def validate_path(path: str, *, allowed_prefixes: Sequence[str] | None = None) -> str:
    return _call("validate_path", path=path, allowed_prefixes=allowed_prefixes)


def _glob_search_files(files: dict[str, Any], pattern: str, path: str | None = None) -> str:
    return _call("glob_search_files", files=files, pattern=pattern, path=path)


def grep_matches_from_files(
    files: dict[str, Any],
    pattern: str,
    path: str | None = None,
    glob: str | None = None,
    *,
    max_count: int | None = None,
    ignore_case: bool = False,
) -> GrepResult:
    return GrepResult(
        **_call(
            "grep_matches_from_files",
            files=files,
            pattern=pattern,
            path=path,
            glob=glob,
            max_count=max_count,
            ignore_case=ignore_case,
        )
    )


def format_grep_matches(matches: list[GrepMatch], output_mode: _OutputMode) -> str:
    return _call("format_grep_matches", matches=matches, output_mode=output_mode)


def _looks_like_regex(pattern: str) -> bool:
    return _call("looks_like_regex", pattern=pattern)


def regex_literal_hint(pattern: str) -> str | None:
    return _call("regex_literal_hint", pattern=pattern)


__getattr__ = _stubs.attribute(__name__)
