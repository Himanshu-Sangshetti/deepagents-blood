"""What upstream's conftest touches around every test; no behaviour."""

from __future__ import annotations

import libshim

__getattr__ = libshim.attribute(__name__)

_warned_non_table_paths: set[tuple[str, ...]] = set()
