"""What upstream's conftest touches around every test; no behaviour."""

from __future__ import annotations

from types import SimpleNamespace

import libshim

__getattr__ = libshim.attribute(__name__)

DARK_COLORS = SimpleNamespace(
    primary="#7AA2F7",
    secondary="#BB9AF7",
    accent="#9ECE6A",
    panel="#25283B",
    success="#9ECE6A",
    warning="#EB8B46",
    error="#F7768E",
    muted="#545C7E",
    mode_bash="#F7768E",
    mode_command="#BB9AF7",
    mode_incognito="#2DD4BF",
    skill="#A78BFA",
    skill_hover="#C4B5FD",
    tool="#EB8B46",
    tool_hover="#FFCB91",
    foreground="#C0CAF5",
    background="#11121D",
    surface="#1A1B2E",
)


def get_css_variable_defaults(*, dark: bool = True) -> dict[str, str]:
    """The app's own CSS variables; not ported."""
    return {}
