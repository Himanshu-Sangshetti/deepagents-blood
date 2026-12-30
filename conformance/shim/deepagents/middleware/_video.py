"""Only what upstream's conftest needs to start."""

import functools

from deepagents import _stubs


@functools.lru_cache(maxsize=1)
def video_dependencies_available() -> bool:
    raise _stubs.NotPortedError("video support is not ported to Blood")


__getattr__ = _stubs.attribute(__name__)
