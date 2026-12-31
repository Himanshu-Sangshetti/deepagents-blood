"""Lightweight text-formatting helpers. Answered by libs/code/src/formatting.blood."""

from __future__ import annotations

import sys
from functools import cache

import libshim

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)


def format_duration(seconds: float) -> str:
    return rpc("format_duration", seconds=repr(float(seconds)))


def macos_force_24_hour_time() -> bool | None:
    return rpc("macos_force_24_hour_time")


@cache
def uses_24_hour_clock() -> bool:
    return rpc("uses_24_hour_clock", platform=sys.platform, forced=macos_force_24_hour_time())


def format_message_timestamp(timestamp: float) -> str | None:
    return rpc("format_message_timestamp", timestamp=repr(timestamp), use_24_hour=uses_24_hour_clock())
