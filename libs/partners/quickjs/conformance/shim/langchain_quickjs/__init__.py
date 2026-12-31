"""`langchain_quickjs` as upstream's tests see it, answered by libs/partners/quickjs in Blood. A test harness, not a product."""

import libshim

from langchain_quickjs import _blood  # noqa: F401  # Loaded first, so the scoreboard can count its answers.

__getattr__ = libshim.package(__name__)
