"""What upstream's conftest touches around every test; no behaviour."""

from __future__ import annotations

import libshim

__getattr__ = libshim.attribute(__name__)

_message_count_cache: dict[str, object] = {}
_initial_prompt_cache: dict[str, object] = {}
_recent_threads_cache: dict[object, object] = {}
