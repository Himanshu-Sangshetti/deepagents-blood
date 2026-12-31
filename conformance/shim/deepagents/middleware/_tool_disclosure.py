"""`deepagents.middleware._tool_disclosure`: placement and gating decided by Blood, tool schemas marshalled here."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableBinding
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool

import deepagents._agent as _agent
from deepagents import _blood
import deepagents.middleware._utils as _utils

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)

DEFER_LOADING = "defer_loading"
ToolBlock = dict[str, Any]


@dataclass
class ToolDisclosure:
    """The tools one model call discloses mid-conversation, and where each is anchored."""

    deferred: dict[str, BaseTool] = field(default_factory=dict)
    added: dict[str, BaseTool] = field(default_factory=dict)
    anchors: dict[str, int] = field(default_factory=dict)

    def tools(self) -> dict[str, BaseTool]:
        return {**self.deferred, **self.added}

    def discard(self, name: str) -> None:
        for disclosed in (self.deferred, self.added, self.anchors):
            disclosed.pop(name, None)


def tool_name(tool: BaseTool | dict[str, Any]) -> str | None:
    if isinstance(tool, BaseTool):
        return tool.name
    function = tool.get("function")
    return tool.get("name") or (function.get("name") if isinstance(function, dict) else None)


def unwrap_bound(model: object) -> object:
    return model.bound if isinstance(model, RunnableBinding) else model


def _messages_raw(messages: Sequence[Any]) -> list[dict[str, Any]]:
    wire = _agent.Wire(_blood.Host())
    return [wire.dump(message) for message in messages]


def insertion_point(messages: Sequence[Any], anchor: int) -> int:
    return _blood.call("middleware.tool_disclosure.insertion_point", messages=_messages_raw(messages), anchor=anchor)


def insert_disclosures(
    messages: Sequence[Any],
    disclosure: ToolDisclosure,
    build: Callable[[BaseTool], ToolBlock],
) -> list[Any]:
    tools = disclosure.tools()
    plan = _blood.call(
        "middleware.tool_disclosure.plan",
        messages=_messages_raw(messages),
        tools=[{"name": name, "anchor": disclosure.anchors[name]} for name in tools],
    )
    result = list(messages)
    for group in plan:
        block = SystemMessage(content=[build(tools[name]) for name in group["names"]])
        result.insert(group["index"], block)
    return result


def bind_disclosures(
    request_tools: Sequence[BaseTool | dict[str, Any]],
    disclosure: ToolDisclosure,
) -> list[BaseTool | dict[str, Any]]:
    def tag(tool: Any) -> Any:
        return {"id": id(tool)} if isinstance(tool, BaseTool) else None

    plan = _blood.call(
        "middleware.tool_disclosure.bind",
        request_tools=[{"name": tool_name(tool), "tag": tag(tool)} for tool in request_tools],
        deferred=[{"name": name, "tag": tag(tool)} for name, tool in disclosure.deferred.items()],
        added=[{"name": name} for name in disclosure.added],
    )
    undefer = set(plan["undefer"])
    tools: list[BaseTool | dict[str, Any]] = []
    for index, tool in enumerate(request_tools):
        if index in undefer and isinstance(tool, BaseTool):
            extras = {key: value for key, value in (tool.extras or {}).items() if key != DEFER_LOADING}
            tools.append(tool.model_copy(update={"extras": extras}))
        else:
            tools.append(tool)
    return [*tools, *(disclosure.added[name] for name in plan["added"])]


def discard_rejected_schemas(disclosure: ToolDisclosure, model: object) -> None:
    chat_model = unwrap_bound(model)
    if not _utils.is_anthropic_chat_model(chat_model):
        return
    from langchain_anthropic import convert_to_anthropic_tool

    tools = disclosure.tools()
    schemas = []
    for name, tool in tools.items():
        schema = convert_to_anthropic_tool(tool).get("input_schema")
        schemas.append({"name": name, "input_schema": schema if isinstance(schema, dict) else None})
    rejected = _blood.call(
        "middleware.tool_disclosure.discard",
        tools=schemas,
        facts=_agent.model_facts(chat_model),
    )
    for entry in rejected:
        logger.warning(
            "Not disclosing tool '%s': its input_schema has a top-level %s, which the Anthropic API does not support",
            entry["name"],
            "/".join(entry["keys"]),
        )
        disclosure.discard(entry["name"])


def inline_block_builder(model: object) -> Callable[[BaseTool], ToolBlock] | None:
    chat_model = unwrap_bound(model)
    provider = _blood.call("middleware.tool_disclosure.inline_provider", facts=_agent.model_facts(chat_model))
    if provider == "anthropic":
        return _anthropic_tool_addition
    if provider == "openai":
        return _openai_additional_tools
    return None


def _anthropic_tool_addition(tool: BaseTool) -> ToolBlock:
    from langchain_anthropic import convert_to_anthropic_tool

    definition: dict[str, Any] = dict(convert_to_anthropic_tool(tool))
    definition.pop(DEFER_LOADING, None)
    definition.pop("cache_control", None)
    return {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": definition}}


def _openai_additional_tools(tool: BaseTool) -> ToolBlock:
    function: dict[str, Any] = {"type": "function", **convert_to_openai_tool(tool)["function"]}
    function.pop(DEFER_LOADING, None)
    return {"type": "additional_tools", "role": "developer", "tools": [function]}


def disclose_tools(request: Any, disclosure: ToolDisclosure) -> Any:
    discard_rejected_schemas(disclosure, request.model)
    if not disclosure.anchors:
        return request
    build = inline_block_builder(request.model)
    if build is None:
        return request.override(tools=bind_disclosures(request.tools, disclosure))
    return request.override(messages=insert_disclosures(request.messages, disclosure, build))
