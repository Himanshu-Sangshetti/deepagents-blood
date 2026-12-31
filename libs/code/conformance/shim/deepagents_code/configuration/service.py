"""What upstream's conftest touches around every test; no behaviour."""

from __future__ import annotations

import libshim

__getattr__ = libshim.attribute(__name__)


def invalidate_config_sources() -> None:
    """Nothing is cached on this side."""
