"""Unicode security helpers for deceptive text and URL checks. Answered by libs/code/src/unicode_security.blood."""

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from functools import cache
from typing import Any

import libshim

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)


@cache
def _confusables() -> dict[str, str]:
    return dict(rpc("confusables"))


class _Confusables(Mapping):
    def __getitem__(self, key: str) -> str:
        return _confusables()[key]

    def __iter__(self):
        return iter(_confusables())

    def __len__(self) -> int:
        return len(_confusables())


@cache
def _url_arg_keys() -> frozenset[str]:
    return frozenset(rpc("url_arg_keys"))


class _UrlArgKeys(Set):
    def __contains__(self, key: object) -> bool:
        return key in _url_arg_keys()

    def __iter__(self):
        return iter(_url_arg_keys())

    def __len__(self) -> int:
        return len(_url_arg_keys())


CONFUSABLES: Mapping[str, str] = _Confusables()
URL_ARG_KEYS: Set[str] = _UrlArgKeys()


@dataclass(frozen=True, slots=True)
class UnicodeIssue:
    position: int
    character: str
    codepoint: str
    name: str

    def __post_init__(self) -> None:
        rpc("check_unicode_issue", character=self.character, codepoint=self.codepoint)


@dataclass(frozen=True, slots=True)
class UrlSafetyResult:
    safe: bool
    decoded_domain: str | None
    warnings: tuple[str, ...]
    issues: tuple[UnicodeIssue, ...]


def detect_dangerous_unicode(text: str) -> list[UnicodeIssue]:
    return [UnicodeIssue(**issue) for issue in rpc("detect_dangerous_unicode", text=text)]


def strip_dangerous_unicode(text: str) -> str:
    return rpc("strip_dangerous_unicode", text=text)


def sanitize_control_chars(
    text: str, *, keep_newlines: bool = False, collapse_whitespace: bool = True, max_length: int | None = None
) -> str:
    return rpc(
        "sanitize_control_chars",
        text=text,
        keep_newlines=keep_newlines,
        collapse_whitespace=collapse_whitespace,
        max_length=max_length,
    )


def is_safe_file_path(path: str) -> bool:
    return rpc("is_safe_file_path", path=path)


def render_with_unicode_markers(text: str) -> str:
    return rpc("render_with_unicode_markers", text=text)


def summarize_issues(issues: list[UnicodeIssue], *, max_items: int = 3) -> str:
    return rpc("summarize_issues", entries=[f"{i.codepoint} {i.name}" for i in issues], max_items=max_items)


def format_warning_detail(warnings: tuple[str, ...], *, max_shown: int = 2) -> str:
    return rpc("format_warning_detail", warnings=list(warnings), max_shown=max_shown)


def check_url_safety(url: str) -> UrlSafetyResult:
    result = rpc("check_url_safety", url=url)
    return UrlSafetyResult(
        safe=result["safe"],
        decoded_domain=result["decoded_domain"],
        warnings=tuple(result["warnings"]),
        issues=tuple(UnicodeIssue(**issue) for issue in result["issues"]),
    )


def iter_string_values(data: dict[str, Any], *, prefix: str = "") -> list[tuple[str, str]]:
    return [(f"{prefix}.{path}" if prefix else path, value) for path, value in rpc("iter_string_values", data=data)]


def looks_like_url_key(arg_path: str) -> bool:
    return rpc("looks_like_url_key", arg_path=arg_path)
