"""`deepagents_talon` as upstream's tests see it, answered by libs/talon in Blood. A test harness, not a product."""

import libshim

from deepagents_talon import _blood  # noqa: F401  # Loaded first, so the scoreboard can count its answers.

__getattr__ = libshim.package(__name__)
