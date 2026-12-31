"""MCP config loading and tool naming. Answered by libs/code/src/mcp_tools_*.blood; loading tools is not ported."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

import libshim

from deepagents_code import _paths

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)
logger = logging.getLogger(__name__)

PATHS = _paths.PATHS
_MCP_TOOL_NAME_MAX_LENGTH = 64
_MCP_ORIGINAL_TOOL_NAME_KEY = "_deepagents_code_mcp_tool"


def _absolute(path: str | Path) -> str:
    """For Blood, whose working directory is not the caller's. `..` stays: after a symlink it cannot be folded."""
    return os.path.join(os.getcwd(), path)


def _warned(function: str, /, **params: Any) -> Any:
    reply = rpc(function, **params)
    for message in reply["warnings"]:
        logger.warning("%s", message)
    return reply["result"]


@dataclass(frozen=True, slots=True)
class MCPToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class MCPServerInfo:
    name: str
    transport: str
    tools: tuple[MCPToolInfo, ...] = ()
    status: str = "ok"
    error: str | None = None
    pending_reconnect: bool = False
    uses_oauth: bool = False
    duration_ms: int | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        rpc(
            "check_server_info",
            name=self.name,
            status=self.status,
            error=self.error,
            has_tools=bool(self.tools),
            pending_reconnect=self.pending_reconnect,
        )


class MCPConfigError(ValueError):
    """An MCP configuration file is malformed or structurally invalid."""


def _resolve_server_type(server_config: Mapping[str, Any]) -> str:
    return rpc("resolve_server_type", server_config=server_config)


def _validate_server_config(server_name: str, server_config: dict[str, Any]) -> None:
    rpc("validate_server_config", server_name=server_name, server_config=server_config)


def _json_error_snippet(doc: str, lineno: int, colno: int, *, pos: int | None = None) -> str | None:
    return rpc("json_error_snippet", doc=doc, lineno=max(lineno, 0), colno=max(colno, 0), pos=pos)


def load_mcp_config(config_path: str) -> dict[str, Any]:
    reply = rpc("load_mcp_config", path=_absolute(config_path), shown=str(config_path))
    if "json_error" in reply:
        raise json.JSONDecodeError(**{"msg" if k == "message" else k: v for k, v in reply["json_error"].items()})
    return reply["config"]


def load_mcp_config_with_error(config_path: Path) -> tuple[dict[str, Any] | None, str | None]:
    return tuple(_warned("load_mcp_config_with_error", path=_absolute(config_path)))


def _load_mcp_config_top_level_with_error(config_path: Path) -> tuple[dict[str, Any] | None, str | None]:
    return tuple(_warned("load_top_level_with_error", path=_absolute(config_path)))


def load_mcp_config_lenient(config_path: Path, *, disabled_servers: Collection[str] = ()) -> dict[str, Any] | None:
    return _warned("load_mcp_config_lenient", path=_absolute(config_path), disabled=list(disabled_servers))


def load_merged_mcp_configs_lenient(
    config_paths: Collection[Path], *, disabled_servers: Collection[str] = ()
) -> dict[str, Any] | None:
    return _warned(
        "load_merged_mcp_configs_lenient",
        paths=[_absolute(path) for path in config_paths],
        disabled=list(disabled_servers),
    )


def merge_mcp_configs(configs: list[dict[str, Any]]) -> dict[str, Any]:
    return rpc("merge_mcp_configs", configs=configs)["config"]


def _merge_mcp_configs_with_sources(
    configs: list[tuple[Path, dict[str, Any]]],
) -> tuple[dict[str, Any], dict[str, Path]]:
    reply = rpc("merge_mcp_configs", configs=[config for _, config in configs])
    return reply["config"], {name: configs[index][0] for name, index in reply["sources"].items()}


def resolve_mcp_server_sources(config_paths: Collection[Path]) -> dict[str, Path]:
    paths = list(config_paths)
    sources = _warned("resolve_mcp_server_sources", paths=[_absolute(path) for path in paths])
    return {name: paths[index] for name, index in sources.items()}


class ProjectServerSummary(NamedTuple):
    name: str
    kind: str
    summary: str


def extract_stdio_server_commands(config: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    return [tuple(row) for row in rpc("extract_stdio_server_commands", config=config)]


def extract_project_server_summaries(config: dict[str, Any]) -> list[ProjectServerSummary]:
    return [ProjectServerSummary(*row) for row in rpc("extract_project_server_summaries", config=config)]


def _config_uses_env_interpolation(server_config: dict[str, Any]) -> bool:
    return rpc("config_uses_env_interpolation", server_config=server_config)


class MCPConfigScope(StrEnum):
    USER = "user"
    PROJECT = "project"


@dataclass(frozen=True, slots=True)
class DiscoveredMCPConfig:
    path: Path
    scope: MCPConfigScope
    project_root: Path | None = None

    def __post_init__(self) -> None:
        if (self.scope is MCPConfigScope.PROJECT) != (self.project_root is not None):
            need = "requires" if self.scope is MCPConfigScope.PROJECT else "must not carry"
            msg = f"{self.scope} MCP config {need} a project root: {self.path}"
            raise ValueError(msg)


class MCPConfigIdentity(StrEnum):
    SAME = "same"
    DIFFERENT = "different"
    UNKNOWN = "unknown"


def _same_config_location(first: Path, second: Path) -> MCPConfigIdentity:
    return MCPConfigIdentity(
        _warned("same_config_location", first=_absolute(first), second=_absolute(second))
    )


def is_user_mcp_config_path(path: Path) -> bool:
    return _same_config_location(path, PATHS.profile.mcp_config_file) is MCPConfigIdentity.SAME


def discover_mcp_config_sources(*, project_context: Any = None) -> list[DiscoveredMCPConfig]:
    if project_context is not None:
        root = project_context.project_root or project_context.user_cwd
    else:
        from deepagents_code.project_utils import find_project_root

        root = find_project_root() or Path.cwd()
    project = _paths.project_paths(root)
    candidates = [
        (PATHS.profile.mcp_config_file, MCPConfigScope.USER, None),
        (project.config_mcp_config_file, MCPConfigScope.PROJECT, root),
        (project.root_mcp_config_file, MCPConfigScope.PROJECT, root),
    ]
    found = _warned(
        "discover_configs",
        candidates=[
            {"path": str(path), "scope": scope.value, "project_root": None if base is None else str(base)}
            for path, scope, base in candidates
        ],
    )
    return [
        DiscoveredMCPConfig(
            Path(row["path"]),
            MCPConfigScope(row["scope"]),
            None if row["project_root"] is None else Path(row["project_root"]),
        )
        for row in found
    ]


@dataclass(frozen=True, slots=True)
class MCPConfigSources:
    user_paths: tuple[Path, ...]
    project_paths: tuple[Path, ...]
    project_roots: Mapping[Path, Path]

    @classmethod
    def from_sources(cls, found: Sequence[DiscoveredMCPConfig]) -> MCPConfigSources:
        project = [s for s in found if s.scope is MCPConfigScope.PROJECT]
        return cls(
            user_paths=tuple(s.path for s in found if s.scope is MCPConfigScope.USER),
            project_paths=tuple(s.path for s in project),
            project_roots=MappingProxyType({s.path: s.project_root for s in project if s.project_root is not None}),
        )


def _mcp_tool_name(server_name: str, tool_name: str) -> str:
    return rpc("mcp_tool_name", server_name=server_name, tool_name=tool_name)


def _unique_mcp_tool_names(identities: Sequence[tuple[str, str]]) -> dict[tuple[str, str], str]:
    rows = rpc("unique_mcp_tool_names", identities=[list(identity) for identity in identities])
    return {(server, tool): name for server, tool, name in rows}


def _apply_tool_filter(tools: Sequence[Any], server_name: str, server_config: dict[str, Any]) -> Sequence[Any]:
    entries = []
    for tool in tools:
        original = (tool.metadata if isinstance(tool.metadata, dict) else {}).get(_MCP_ORIGINAL_TOOL_NAME_KEY)
        entries.append({"name": tool.name, "original": original if isinstance(original, str) else None})
    reply = rpc(
        "apply_tool_filter",
        tools=entries,
        server_name=server_name,
        server_config={k: v for k, v in server_config.items() if k in {"allowedTools", "disabledTools"}},
    )
    if not reply["field"]:
        return tools
    if reply["missing"]:
        logger.warning(
            "MCP server '%s' %s entries matched no tools: %s",
            server_name,
            reply["field"],
            ", ".join(reply["missing"]),
        )
    return [tools[index] for index in reply["keep"]]
