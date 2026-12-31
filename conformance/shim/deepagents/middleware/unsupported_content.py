"""`deepagents.middleware.unsupported_content`: filtering answered by Blood."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from langchain.agents.middleware.types import AgentMiddleware, AgentState, TracePolicy, omit_payload

import deepagents._agent as _agent
from deepagents import _blood

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from langchain.agents.middleware.types import ModelRequest, ModelResponse


class UnsupportedContentMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Replace multimodal input blocks the active model can't accept with a text notice."""

    trace_policy = TracePolicy(process_inputs=omit_payload)

    def _filter_request(self, request: Any) -> Any:
        wire = _agent.Wire(_blood.Host())
        result = _blood.call(
            "middleware.unsupported_content.filter",
            messages=[wire.dump(m) for m in request.messages],
            model_facts=wire.model_facts(request.model),
        )
        if not result["changed"]:
            return request
        messages = list(request.messages)
        for item in result["messages"]:
            messages[item["index"]] = wire.load(item["message"])
        return request.override(messages=messages)

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        return handler(self._filter_request(request))

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        return await handler(self._filter_request(request))
