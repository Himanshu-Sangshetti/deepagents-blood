"""`deepagents.middleware._tool_exclusion`, with filtering and refusal answered by Blood."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from langchain.agents.middleware.types import AgentMiddleware

import deepagents._agent as _agent
from deepagents import _blood

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from langchain.agents.middleware.types import ModelRequest, ModelResponse
    from langchain_core.messages import AIMessage, ToolMessage
    from langgraph.types import Command


def _tool_name(tool: Any) -> str | None:
    if isinstance(tool, dict):
        name = tool.get("name")
        return name if isinstance(name, str) else None
    name = getattr(tool, "name", None)
    return name if isinstance(name, str) else None


class _ToolExclusionMiddleware(AgentMiddleware[Any, Any, Any]):
    """Filter excluded tools from model requests and reject calls naming one."""

    def __init__(self, *, excluded: frozenset[str]) -> None:
        self._excluded = excluded

    def _filtered(self, request: Any) -> Any:
        tools = request.tools
        answer = _blood.call(
            "middleware.tool_exclusion.filter",
            excluded=sorted(self._excluded),
            tools=[_tool_name(t) for t in tools],
        )
        if not answer["active"]:
            return request
        return request.override(tools=[tools[i] for i in answer["kept"]])

    def _rejection(self, request: Any) -> Any:
        call = request.tool_call
        answer = _blood.call(
            "middleware.tool_exclusion.rejection",
            excluded=sorted(self._excluded),
            name=call.get("name"),
            id=call.get("id"),
        )
        if answer is None:
            return None
        return _agent.Wire(_blood.Host()).load(answer)

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        return handler(self._filtered(request))

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> Any:
        return await handler(self._filtered(request))

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], ToolMessage | Command]) -> Any:
        return self._rejection(request) or handler(request)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[ToolMessage | Command]]) -> Any:
        return self._rejection(request) or await handler(request)
