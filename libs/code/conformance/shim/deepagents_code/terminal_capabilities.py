"""What upstream's conftest touches around every test; no behaviour."""

from __future__ import annotations

import libshim

__getattr__ = libshim.attribute(__name__)


def supports_kitty_keyboard_protocol() -> bool:
    raise NotImplementedError


supports_kitty_keyboard_protocol.cache_clear = lambda: None
