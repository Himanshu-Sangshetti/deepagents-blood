"""Validation and environment expansion for MCP server config. Answered by libs/code/src/mcp_config.blood."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import libshim

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)


def _environment() -> dict[str, str]:
    """`config.active_environment()`, or the process's own until `config` is ported."""
    from deepagents_code import config

    try:
        return dict(config.active_environment())
    except rpc.blood.NotPortedError:
        return dict(os.environ)


def preview_env_interpolation(value: str) -> str:
    return rpc("preview_env_interpolation", value=value, env=_environment())


def resolve_mcp_server_env(server_name: str, server_config: Mapping[str, object]) -> dict[str, Any]:
    return rpc(
        "resolve_mcp_server_env",
        server_name=server_name,
        server_config=dict(server_config),
        env=_environment(),
    )
