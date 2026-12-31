"""`deepagents.middleware._message_eviction`, answered by Blood."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.messages import BaseMessage, ToolMessage

from deepagents import _stubs
from deepagents.backends.utils import TRUNCATION_MARKER_TEMPLATE  # noqa: F401
from deepagents.middleware._fs_host import Held
from deepagents.middleware.filesystem import PREVIEW_LINE_CHAR_LIMIT, _call  # noqa: F401

__getattr__ = _stubs.attribute(__name__)


@dataclass(frozen=True, slots=True)
class ContentPreview:
    text: str
    lines_omitted: bool
    lines_clipped: bool


def _preview_note(*, lines_omitted: bool, lines_clipped: bool = False, subject: str = "result") -> str:
    return _call("preview_note", lines_omitted=lines_omitted, lines_clipped=lines_clipped, subject=subject)


def _create_content_preview(content_str: str, *, head_lines: int = 5, tail_lines: int = 5) -> ContentPreview:
    return ContentPreview(**_call("content_preview", content=content_str, head_lines=head_lines, tail_lines=tail_lines))


def _extract_text_from_message(message: BaseMessage) -> str:
    return _call("message_text", message=Held().put(message))


def _build_evicted_content(message: ToolMessage, replacement_text: str) -> Any:
    return _call("evicted_content", message=Held().put(message), replacement=replacement_text)


def _render_too_large_tool_msg(*, tool_call_id: str, file_path: str, content_str: str) -> str:
    return _call("too_large_tool_text", tool_call_id=tool_call_id, file_path=file_path, content=content_str)
