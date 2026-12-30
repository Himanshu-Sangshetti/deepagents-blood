"""Only what upstream's conftest needs to start."""

from deepagents import _stubs


def reset_deprecation_dedupe(*targets: object) -> None:
    """Nothing here is decorated with `@deprecated` yet, so there are no warned flags to clear."""


__getattr__ = _stubs.attribute(__name__)
