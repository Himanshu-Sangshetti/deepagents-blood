"""`deepagents.middleware._utils`, with model-type checks answered by Blood."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import SystemMessage

import deepagents._agent as _agent
from deepagents import _blood


def append_to_system_message(system_message: SystemMessage | None, text: str) -> SystemMessage:
    """Append text to a system message."""
    wire = _agent.Wire(_blood.Host())
    raw = wire.dump(system_message) if system_message is not None else None
    result = _blood.call("middleware.utils.append_to_system", system=raw, text=text)
    return wire.load(result)


def _provider(provider: str, model: object) -> bool:
    return _blood.call("middleware.utils.provider", facts=_agent.model_facts(model), provider=provider)


def is_anthropic_chat_model(model: object) -> Any:
    return _provider("anthropic", model)


def is_openai_chat_model(model: object) -> Any:
    return _provider("openai", model)


def is_bedrock_chat_model(model: object) -> bool:
    return _provider("bedrock", model)


def is_fireworks_chat_model(model: object) -> bool:
    return _provider("fireworks", model)
