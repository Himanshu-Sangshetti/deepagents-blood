"""`deepagents.middleware._prompt_caching`, with caching decisions and edits answered by Blood."""

from __future__ import annotations

import functools
import sys
from typing import TYPE_CHECKING, Any

from langchain.agents.middleware.types import AgentMiddleware, TracePolicy, omit_payload

import deepagents._agent as _agent
from deepagents import _blood, _stubs

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from langchain.agents.middleware.types import ModelRequest, ModelResponse

__getattr__ = _stubs.attribute(__name__)


def _apply(name: str, request: Any) -> Any:
    wire = _agent.Wire(_blood.Host())
    raw = wire.request_value(request)
    answer = _blood.call("middleware.prompt_caching.apply", name=name, request=raw)
    if not answer["changed"]:
        return None
    updated = answer["request"]
    overrides: dict[str, Any] = {"model_settings": wire.decode(updated.get("settings") or {})}
    if updated.get("system") is not None:
        overrides["system_message"] = wire.load(updated["system"])
    if updated.get("tools") is not None:
        overrides["tools"] = wire.tools_from_specs(updated.get("tools"))
    return request.override(**overrides)


class _LazyPromptCachingMiddleware(AgentMiddleware):
    """Stand-in that asks Blood whether a provider prompt-caching rule applies to the active model."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    _package: str = ""
    _class_name: str = ""

    def __init__(self) -> None:
        super().__init__()

    @property
    def name(self) -> str:
        return self._class_name

    @property
    def excluded_as(self) -> type[AgentMiddleware]:
        module = sys.modules.get(f"{self._package}.middleware.prompt_caching")
        real_cls = getattr(module, self._class_name, None) if module is not None else None
        return real_cls if isinstance(real_cls, type) else type(self)

    def _wrap(self, request: Any) -> Any:
        return _apply(self._class_name, request) or request

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> Any:
        return handler(self._wrap(request))

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> Any:
        return await handler(self._wrap(request))


class _LazyAnthropicPromptCachingMiddleware(_LazyPromptCachingMiddleware):
    _package = "langchain_anthropic"
    _class_name = "AnthropicPromptCachingMiddleware"


class _LazyBedrockPromptCachingMiddleware(_LazyPromptCachingMiddleware):
    _package = "langchain_aws"
    _class_name = "BedrockPromptCachingMiddleware"


class _LazyFireworksPromptCachingMiddleware(_LazyPromptCachingMiddleware):
    _package = "langchain_fireworks"
    _class_name = "FireworksPromptCachingMiddleware"


class _LazyOpenAIPromptCachingMiddleware(_LazyPromptCachingMiddleware):
    _package = "langchain_openai"
    _class_name = "OpenAIPromptCachingMiddleware"


@functools.lru_cache(maxsize=None)
def _prompt_caching_middleware_class(package: str, name: str) -> Any:
    raise _blood.NotPortedError("host provider middleware discovery is not part of the Blood port")


def _create_bedrock_prompt_caching_middleware() -> AgentMiddleware:
    return _LazyBedrockPromptCachingMiddleware()


def _create_fireworks_prompt_caching_middleware() -> AgentMiddleware:
    return _LazyFireworksPromptCachingMiddleware()


def _create_openai_prompt_caching_middleware() -> AgentMiddleware:
    return _LazyOpenAIPromptCachingMiddleware()


def append_prompt_caching_middleware(middleware: list[AgentMiddleware]) -> None:
    """Append lazy provider-specific prompt caching middleware."""
    middleware.append(_LazyAnthropicPromptCachingMiddleware())
    middleware.append(_LazyBedrockPromptCachingMiddleware())
    middleware.append(_LazyFireworksPromptCachingMiddleware())
    middleware.append(_LazyOpenAIPromptCachingMiddleware())
