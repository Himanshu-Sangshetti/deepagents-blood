"""`deepagents.middleware.patch_tool_calls`, answered by Blood."""

from typing import Any

from langchain.agents.middleware import AgentMiddleware, AgentState, TracePolicy, omit_payload
from langgraph.graph.message import REMOVE_ALL_MESSAGES  # noqa: F401
from langgraph.runtime import Runtime

import deepagents._agent as _agent
from deepagents import _blood


class PatchToolCallsMiddleware(AgentMiddleware):
    """Middleware to patch dangling tool calls in the messages history."""

    trace_policy = TracePolicy(process_inputs=omit_payload)

    def before_agent(self, state: AgentState, runtime: Runtime[Any]) -> dict[str, Any] | None:  # noqa: ARG002
        """Before the agent runs, handle dangling tool calls from any AIMessage."""
        wire = _agent.Wire(_blood.Host())
        update = _blood.call("middleware.patch_tool_calls.before_agent", host=wire.host, state=wire.update(state))
        return None if update is None else wire.state(update)
