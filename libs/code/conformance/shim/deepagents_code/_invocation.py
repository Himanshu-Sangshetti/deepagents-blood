"""What upstream's conftest touches around every test; no behaviour."""

from __future__ import annotations

from functools import lru_cache

import libshim

__getattr__ = libshim.attribute(__name__)

DEFAULT_INVOKED_NAME = "dcode"


@lru_cache(maxsize=1)
def invoked_name() -> str:
    raise NotImplementedError


@lru_cache(maxsize=1)
def log_nonstandard_invoked_name() -> None:
    raise NotImplementedError
