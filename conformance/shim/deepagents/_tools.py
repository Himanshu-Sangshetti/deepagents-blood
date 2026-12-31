"""`deepagents._tools`: Blood names the descriptions to replace, Python copies the tools."""

from __future__ import annotations

from langchain_core.tools import BaseTool

from deepagents import _stubs
from deepagents._blood import call

__getattr__ = _stubs.attribute(__name__)


def _tool_name(tool):
    name = tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None)
    return name if isinstance(name, str) else None


def _apply_tool_description_overrides(tools, overrides):
    if tools is None:
        return None
    tools = list(tools)
    found = call("graph.tool_overrides", names=[_tool_name(t) for t in tools], overrides=dict(overrides))
    out = []
    for tool, description in zip(tools, found, strict=True):
        if description is not None and isinstance(tool, dict):
            tool = {**tool, "description": description}
        elif description is not None and isinstance(tool, BaseTool):
            tool = tool.model_copy(update={"description": description})
        out.append(tool)
    return out
