r"""Shared unified-diff helpers. Answered by libs/code/src/diff_utils.blood."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

import libshim

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)

DIFF_TRUNCATION_MARKER: Final[str] = "..."


def is_truncation_marker(line: str) -> bool:
    return rpc("is_truncation_marker", line=line)


@dataclass(frozen=True, kw_only=True)
class DiffStats:
    additions: int
    deletions: int

    def __post_init__(self) -> None:
        rpc("check_diff_stats", additions=self.additions, deletions=self.deletions)


def split_diff_lines(diff: str) -> list[str]:
    return rpc("split_diff_lines", diff=diff)


def file_header_indexes(lines: list[str]) -> set[int]:
    return set(rpc("file_header_indexes", lines=lines))


def count_diff_change_lines(lines: list[str]) -> DiffStats:
    additions, deletions = rpc("count_diff_change_lines", lines=lines)
    return DiffStats(additions=additions, deletions=deletions)
