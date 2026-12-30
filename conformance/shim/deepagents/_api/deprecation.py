"""Blood words the warning and picks its category; Python raises it, where the caller's frames and filters are.

`deprecated`, `suppress_langchain_deprecation_warning` and the warning classes are `langchain_core`'s, re-exported
as upstream does. The suppression flag they set is sent with each call.
"""

from __future__ import annotations

import warnings

from langchain_core._api.deprecation import (
    _SUPPRESSING_LANGCHAIN_DEPRECATION_WARNING,
    LangChainDeprecationWarning,
    LangChainPendingDeprecationWarning,
    deprecated,
    suppress_langchain_deprecation_warning,
)

from deepagents import _blood

__all__ = [
    "LangChainDeprecationWarning",
    "deprecated",
    "reset_deprecation_dedupe",
    "suppress_langchain_deprecation_warning",
    "warn_deprecated",
]

_CATEGORIES = {cls.__name__: cls for cls in (LangChainDeprecationWarning, LangChainPendingDeprecationWarning)}


def warn_deprecated(
    since: str,
    *,
    message: str = "",
    name: str = "",
    alternative: str = "",
    alternative_import: str = "",
    pending: bool = False,
    obj_type: str = "",
    addendum: str = "",
    removal: str = "",
    package: str = "",
    stacklevel: int = 2,
) -> None:
    emitted = _blood.call(
        "_api.deprecation.warn_deprecated",
        suppressed=_SUPPRESSING_LANGCHAIN_DEPRECATION_WARNING.get(),
        since=since,
        message=message or "",
        name=name,
        alternative=alternative,
        alternative_import=alternative_import,
        pending=pending,
        obj_type=obj_type,
        addendum=addendum,
        removal=removal,
        package=package,
    )
    for warning in emitted:
        # One frame fewer than upstream, which goes through `langchain_core.warn_deprecated`.
        warnings.warn(_CATEGORIES[warning["category"]](warning["message"]), category=LangChainDeprecationWarning, stacklevel=stacklevel + 1)


def reset_deprecation_dedupe(*targets: object) -> None:
    """Out of reach: upstream rewrites the closure cells of `langchain_core`'s `@deprecated` wrappers.

    Nothing here is decorated with `@deprecated`, so upstream's conftest passes no targets. See docs/COMPONENTS.md.
    """
