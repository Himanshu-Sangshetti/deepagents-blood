"""Only what upstream's conftest needs to start."""

from deepagents import _stubs

_BOOTSTRAP_HARNESS_KEYS: frozenset[str] = frozenset()


def _ensure_builtin_profiles_loaded() -> None:
    """The built-in registrations are not ported yet."""


__getattr__ = _stubs.attribute(__name__)
