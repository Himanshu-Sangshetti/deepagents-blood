"""`deepagents.middleware.subagents`: declared so subclasses and type checks work; Blood has no subagents yet."""

from typing import Any

from langchain.agents.middleware import AgentMiddleware

from deepagents import _blood, _stubs

__getattr__ = _stubs.attribute(__name__)


class SubAgentMiddleware(AgentMiddleware):
    """Middleware for providing subagents to an agent via a `task` tool."""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        raise _blood.NotPortedError("deepagents.middleware.subagents.SubAgentMiddleware is not ported to Blood")
