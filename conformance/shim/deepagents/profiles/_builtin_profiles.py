"""Only what upstream's conftest needs to start."""

from deepagents import _stubs


def _ensure_builtin_profiles_loaded() -> None:
    """Profiles are not ported, so there is no registry to fill."""


__getattr__ = _stubs.attribute(__name__)
