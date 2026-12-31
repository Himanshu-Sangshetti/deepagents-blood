"""MCP tool-call middleware. Argument clean-up is answered by libs/code/src/mcp_middleware.blood."""

from __future__ import annotations

import logging
from typing import Any

import libshim

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)
logger = logging.getLogger(__name__)


def normalize_mcp_arguments(arguments: dict[str, Any], input_schema: Any) -> dict[str, Any]:
    dropped = set(rpc("dropped_mcp_arguments", arguments=arguments, input_schema=input_schema))
    if not dropped:
        return arguments
    logger.debug("MCP arg normalize: dropped empty-string keys %s", sorted(dropped))
    return {key: value for key, value in arguments.items() if key not in dropped}
