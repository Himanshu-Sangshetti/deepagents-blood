"""`langchain_vercel_sandbox` as upstream's tests see it, answered by libs/partners/vercel in Blood. A test harness, not a product."""

import libshim

from langchain_vercel_sandbox import _blood  # noqa: F401  # Loaded first, so the scoreboard can count its answers.

__getattr__ = libshim.package(__name__)
