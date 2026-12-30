"""Python lists what is installed; Blood reads it."""

from __future__ import annotations

import logging
from functools import cache
from importlib.metadata import Distribution, distributions
from pathlib import Path

from deepagents import _blood, _stubs

logger = logging.getLogger(__name__)

__getattr__ = _stubs.attribute(__name__, {"__version__": "_version.__version__"})


def _distribution_record(dist: Distribution) -> dict[str, str | None]:
    """Either part of a broken distribution can fail to read."""
    try:
        name = dist.name
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        logger.debug("Could not read distribution name; skipping", exc_info=True)
        name = None
    try:
        direct_url = dist.read_text("direct_url.json")
    except (OSError, TypeError, ValueError):
        logger.debug("Could not read direct_url.json", exc_info=True)
        direct_url = None
    return {"name": name if isinstance(name, str) else None, "direct_url": direct_url}


def _running_package_root() -> Path | None:
    try:
        return Path(__file__).resolve().parent
    except (NameError, OSError, ValueError):
        logger.debug("Could not locate the running deepagents package", exc_info=True)
        return None


def _is_editable_install() -> bool:
    package_root = _running_package_root()
    records = []
    if package_root is not None:
        try:
            for dist in distributions(name="deepagents"):
                records.append(_distribution_record(dist))
        except (OSError, TypeError, ValueError):
            logger.debug("Stopped scanning installed distributions for PEP 610 metadata", exc_info=True)
    root = None if package_root is None else str(package_root)
    return _blood.call("_version._is_editable_install", package_root=root, distributions=records)


def _with_editable_local_version(value: str) -> str:
    return _blood.call("_version._with_editable_local_version", value=value)


@cache
def _lc_version() -> str:
    return _blood.call("_version._lc_version", editable=_is_editable_install())
