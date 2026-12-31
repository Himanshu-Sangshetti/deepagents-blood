"""`deepagents.middleware._parent_notifier`, answered by Blood. Declarations and marshalling only."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse, TracePolicy, omit_payload
from langgraph.config import get_config
from langgraph.errors import GraphInterrupt

from deepagents import _blood
from deepagents.middleware.async_subagents import _PREFIX, _Clients, _context, _plain

logger = logging.getLogger(__name__)


class _ParentNotifierMiddleware(AgentMiddleware):
    """Wake the agent that started this run with `start_async_task`, when the run ends."""

    trace_policy = TracePolicy(process_inputs=omit_payload)

    def __init__(self) -> None:
        super().__init__()
        self._reported: list[str] = []

    def after_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return None

    async def aafter_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        await self._areport(runtime.context, messages=list(state.get("messages") or [])[-1:])
        return None

    @_blood.leaves_conversation
    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        return handler(request)

    @_blood.leaves_conversation
    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        try:
            return await handler(request)
        except GraphInterrupt:
            raise
        except Exception as error:
            await self._areport(request.runtime.context, error=type(error).__name__)
            raise

    async def _areport(self, context: object, *, error: str | None = None, messages: list[Any] | None = None) -> None:
        import deepagents._agent as _agent

        config = get_config()
        configurable = _plain(config.get("configurable") or {}, "deepagents_parent", "thread_id", "checkpoint_ns")
        metadata = _plain(config.get("metadata") or {}, "run_id", "subagent_name", "graph_id", "parent_thread_id", "parent_assistant_id")
        kept = _blood.call(_PREFIX + "gate", configurable=configurable, metadata=metadata, reported=self._reported)["reported"]
        if kept is None:
            return
        self._reported = kept
        wire = _agent.Wire(_blood.Host())
        answer = await _blood.acall(
            _PREFIX + "report",
            host=_blood.Host({"agent_protocol": _Clients().acall}),
            configurable=configurable,
            metadata=metadata,
            context=_context(context),
            error=error,
            values={"messages": [wire.dump(m) for m in messages or []]},
            runtime={},
        )
        if not answer["woken"]:
            logger.debug("No notification run was started")
