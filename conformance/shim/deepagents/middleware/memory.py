"""`deepagents.middleware.memory`, answered by Blood."""

from __future__ import annotations

from typing import Annotated, Any, NotRequired, Optional, TypedDict

from langchain.agents.middleware.types import AgentMiddleware, AgentState, PrivateStateAttr, TracePolicy, omit_payload
from langchain_core.runnables import RunnableConfig

import deepagents._agent as _agent
from deepagents import _blood
from deepagents.middleware._fs_host import GlobPool, operations

MEMORY_SYSTEM_PROMPT: str = _blood.call("middleware.memory.constants")["MEMORY_SYSTEM_PROMPT"]


class MemoryState(AgentState):
    """State schema for `MemoryMiddleware`."""

    memory_contents: NotRequired[Annotated[dict[str, str], PrivateStateAttr]]


class MemoryStateUpdate(TypedDict):
    """State update for `MemoryMiddleware`."""

    memory_contents: dict[str, str]


class MemoryMiddleware(AgentMiddleware[Any, Any, Any]):
    """Middleware for loading agent memory from `AGENTS.md` files."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = MemoryState

    def __init__(
        self,
        *,
        backend: Any,
        sources: list[str],
        add_cache_control: bool = False,
        system_prompt: str | None = MEMORY_SYSTEM_PROMPT,
    ) -> None:
        _blood.call(
            "middleware.memory.configure",
            config={
                "sources": list(sources),
                "add_cache_control": add_cache_control,
                "system_prompt": system_prompt,
            },
        )
        self._backend = backend
        self.sources = sources
        self._add_cache_control = add_cache_control
        self.system_prompt = system_prompt

    def _config(self) -> dict[str, Any]:
        return {
            "sources": list(self.sources),
            "add_cache_control": self._add_cache_control,
            "system_prompt": self.system_prompt,
        }

    def _host(self, *, is_async: bool) -> _blood.Host:
        host = _blood.Host()
        host.operations = operations(host, self._backend, GlobPool(), is_async=is_async)
        return host

    def _format_agent_memory(self, contents: dict[str, str], template: str = MEMORY_SYSTEM_PROMPT) -> str:
        return _blood.call(
            "middleware.memory.format",
            sources=list(self.sources),
            contents=dict(contents),
            template=template,
        )

    def before_agent(self, state: Any, runtime: Any = None, config: Optional[RunnableConfig] = None) -> dict[str, Any] | None:  # noqa: ARG002
        host = self._host(is_async=False)
        wire = _agent.Wire(host)
        result = _blood.call(
            "middleware.memory.before_agent",
            host=host,
            config=self._config(),
            state=wire.update(state),
        )
        return None if result is None else wire.state(result)

    async def abefore_agent(self, state: Any, runtime: Any = None, config: Optional[RunnableConfig] = None) -> dict[str, Any] | None:  # noqa: ARG002
        host = self._host(is_async=True)
        wire = _agent.Wire(host)
        result = await _blood.acall(
            "middleware.memory.before_agent",
            host=host,
            config=self._config(),
            state=wire.update(state),
        )
        return None if result is None else wire.state(result)

    def modify_request(self, request: Any) -> Any:
        host = _blood.Host()
        wire = _agent.Wire(host)
        state = request.state
        result = _blood.call(
            "middleware.memory.modify_request",
            host=host,
            config=self._config(),
            system=None if request.system_message is None else wire.dump(request.system_message),
            state=wire.update(state) if state is not None else {},
            model_facts=wire.model_facts(request.model),
        )
        if not result["changed"]:
            return request
        return request.override(system_message=wire.load(result["system"]))

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        return handler(self.modify_request(request))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        return await handler(self.modify_request(request))
