"""What upstream's conftest touches around every test; no behaviour."""

from __future__ import annotations

from types import SimpleNamespace

import libshim

__getattr__ = libshim.attribute(__name__)

_reconciled_tracing_values: dict[str, str] = {}
_orphaned_tracing_disabled_notice: str | None = None
_bootstrap_state = SimpleNamespace(
    defer_redaction=False, redaction_pending=False, launch_langsmith_env=None, user_langsmith_env=None
)

_dotenv_loaded_values: dict[str, str] = {}
_dotenv_provenance: dict[str, object] = {}


def _langsmith_selectors_from(env: dict[str, str]) -> None:
    """Snapshot of the launch environment; not ported."""


def reset_glyphs_cache() -> None:
    """Nothing is cached on this side."""


class RuntimeState:
    """The process-global state each test gets afresh."""


def _get_deepagents_version() -> None:
    """Cleared before every test; not ported."""


_get_deepagents_version.cache_clear = lambda: None
