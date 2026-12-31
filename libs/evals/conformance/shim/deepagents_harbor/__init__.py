"""`deepagents_harbor` as upstream's tests see it, answered by libs/evals in Blood. A test harness, not a product."""

import libshim

from deepagents_harbor import _blood  # noqa: F401  # Loaded first, so the scoreboard can count its answers.

__getattr__ = libshim.package(__name__)
