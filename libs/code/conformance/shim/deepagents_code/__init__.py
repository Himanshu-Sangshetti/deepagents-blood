"""`deepagents_code` as upstream's tests see it, answered by libs/code in Blood. A test harness, not a product."""

import libshim

from deepagents_code import _blood  # noqa: F401  # Loaded first, so the scoreboard can count its answers.

__getattr__ = libshim.package(__name__)
