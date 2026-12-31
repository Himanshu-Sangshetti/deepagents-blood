"""The Nemotron 3 Ultra middleware. Blood decides; Python reads and changes LangChain's objects."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Annotated, Any, NotRequired

from langchain.agents.middleware import ToolRetryMiddleware
from langchain.agents.middleware.types import AgentMiddleware, AgentState, ExtendedModelResponse, ModelResponse, PrivateStateAttr, hook_config
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage, add_notification_metadata
from langchain_core.messages.utils import _convert_to_openai_tool_calls

from deepagents import _blood, _stubs
from deepagents.profiles.harness._builtin import register_builtin

_missing = _stubs.attribute(__name__)
_CONSTANTS = {
    "_EMPTY_TOOL_PLACEHOLDER": "empty_tool_placeholder",
    "_DEFAULT_READ_LIMIT": "default_read_limit",
    "_HARNESS_PROFILE_SUFFIX_MARKER": "suffix_marker",
    "_TRANSITION_NUDGE_SOURCE": "transition_source",
}


def _rpc(method, **params):
    return _blood.call("profiles.nemotron." + method, **params)


class _ReadStatusHeader:
    @staticmethod
    def match(line):
        return _rpc("status_header", line=line) or None


_READ_STATUS_HEADER_RE = _ReadStatusHeader()


def __getattr__(name):
    if name in _CONSTANTS:
        return _rpc(_CONSTANTS[name])
    return _missing(name)


def _history(messages):
    import deepagents._agent as _agent

    wire = _agent.Wire(_blood.Host())
    return [wire.dump(m) for m in messages if isinstance(m, BaseMessage)]


def _tool_name_is_domain(name):
    return _rpc("is_domain", name=name)


def _tool_name_is_mutation(name):
    return _rpc("is_mutation", name=name)


def _tool_name(tool):
    if isinstance(tool, dict):
        if isinstance(name := tool.get("name"), str):
            return name
        function = tool.get("function")
        return function["name"] if isinstance(function, dict) and isinstance(function.get("name"), str) else None
    name = getattr(tool, "name", None)
    return name if isinstance(name, str) else None


def _request_tool_names(request):
    return [name for tool in request.tools or [] if (name := _tool_name(tool))]


def _request_messages(request):
    state = request.state or {}
    if isinstance(state, dict) and isinstance(messages := state.get("messages"), list):
        return messages
    return list(request.messages or [])


def _message(nudge):
    message = HumanMessage(content=nudge["content"], name=nudge["source"])
    return add_notification_metadata(message, source=nudge["source"])


def _update(nudge):
    return None if nudge is None else {"messages": [_message(nudge)], **nudge["updates"]}


class NemotronToolCallShim(AgentMiddleware):
    name = "NemotronToolCallShim"

    @staticmethod
    def _fix_args(request):
        call = request.tool_call
        fixed = _rpc("fix_args", name=call.get("name"), args=call.get("args") or {})["args"]
        return request if fixed is None else request.override(tool_call={**call, "args": fixed})

    @staticmethod
    def _normalize(result):
        if isinstance(result, ToolMessage) and _rpc("empty_content", content=result.content):
            return result.model_copy(update={"content": _rpc("empty_tool_placeholder")})
        return result

    def wrap_tool_call(self, request, handler):
        return self._normalize(handler(self._fix_args(request)))

    async def awrap_tool_call(self, request, handler):
        return self._normalize(await handler(self._fix_args(request)))


class ReadFileContinuationNoticeMiddleware(AgentMiddleware):
    name = "ReadFileContinuationNoticeMiddleware"

    @staticmethod
    def _is_numbered_read_file_row(row):
        return _rpc("numbered_row", row=row)

    @staticmethod
    def _annotate(request, result):
        if not isinstance(result, ToolMessage):
            return result
        call = request.tool_call
        args = call.get("args", {}) or {}
        asked = {key: value for key in ("offset", "limit") if isinstance(value := args.get(key), str | int | float)}
        notice = _rpc("read_notice", name=call.get("name"), content=str(result.text), args=asked)["notice"]
        return result if notice is None else result.model_copy(update={"content": str(result.text) + notice})

    def wrap_tool_call(self, request, handler):
        return self._annotate(request, handler(request))

    async def awrap_tool_call(self, request, handler):
        return self._annotate(request, await handler(request))


def _is_rate_limit_exception(exc):
    status = getattr(exc, "status_code", None)
    return _rpc("is_rate_limit", type_name=type(exc).__name__, status=status if isinstance(status, int) else None, message=str(exc))


class ModelRateLimitRetryMiddleware(AgentMiddleware):
    name = "ModelRateLimitRetryMiddleware"

    def __init__(self, retry_delays=None):
        self._retry_delays = tuple(_rpc("retry_delays")) if retry_delays is None else retry_delays

    def wrap_model_call(self, request, handler):
        for delay in (*self._retry_delays, None):
            try:
                return handler(request)
            except Exception as exc:
                if delay is None or not _is_rate_limit_exception(exc):
                    raise
                time.sleep(delay)

    async def awrap_model_call(self, request, handler):
        for delay in (*self._retry_delays, None):
            try:
                return await handler(request)
            except Exception as exc:
                if delay is None or not _is_rate_limit_exception(exc):
                    raise
                await asyncio.sleep(delay)


def _each_ai(result, repair):
    """`repair` over every AI message of whatever a model call answered."""
    if isinstance(result, ExtendedModelResponse):
        return ExtendedModelResponse(model_response=_each_ai(result.model_response, repair), command=result.command)
    if isinstance(result, AIMessage):
        return repair(result)
    if isinstance(result, ModelResponse):
        return ModelResponse(
            result=[repair(m) if isinstance(m, AIMessage) else m for m in result.result],
            structured_response=result.structured_response,
        )
    return result


def _strip_reasoning_tags(message):
    content = message.content
    if not isinstance(content, str):
        return message
    cleaned = _rpc("strip_reasoning", content=content, has_reasoning="reasoning_content" in message.additional_kwargs)
    if cleaned is None:
        return message
    additional = dict(message.additional_kwargs)
    if cleaned["reasoning"] is not None:
        additional["reasoning_content"] = cleaned["reasoning"]
    return message.model_copy(update={"content": cleaned["content"], "additional_kwargs": additional})


class ChatNVIDIAMessageCompatibilityMiddleware(AgentMiddleware):
    name = "ChatNVIDIAMessageCompatibilityMiddleware"

    @staticmethod
    def _repair_message(message):
        missing = _rpc(
            "compat",
            is_ai=isinstance(message, AIMessage),
            has_tool_calls=bool(getattr(message, "tool_calls", None)),
            kwarg_tool_calls="tool_calls" in message.additional_kwargs,
            has_name=bool(message.name),
            kwarg_name="name" in message.additional_kwargs,
        )
        if missing is None:
            return message
        value = _convert_to_openai_tool_calls(message.tool_calls) if missing == "tool_calls" else message.name
        return message.model_copy(update={"additional_kwargs": {**message.additional_kwargs, missing: value}})

    @staticmethod
    def _with_repaired_messages(request):
        original = list(request.messages or [])
        cls = ChatNVIDIAMessageCompatibilityMiddleware
        repaired = [cls._repair_message(m) if isinstance(m, AIMessage | ToolMessage) else m for m in original]
        if all(a is b for a, b in zip(original, repaired, strict=True)):
            return request
        return request.override(messages=repaired)

    def wrap_model_call(self, request, handler):
        return handler(self._with_repaired_messages(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._with_repaired_messages(request))


class NemotronReasoningTagCleanupMiddleware(AgentMiddleware):
    name = "NemotronReasoningTagCleanupMiddleware"

    def wrap_model_call(self, request, handler):
        return _each_ai(handler(request), _strip_reasoning_tags)

    async def awrap_model_call(self, request, handler):
        return _each_ai(await handler(request), _strip_reasoning_tags)


class NemotronTextToolCallParser(AgentMiddleware):
    name = "NemotronTextToolCallParser"

    @staticmethod
    def _repair_message(message, valid_tools=None):
        if message.tool_calls:
            return message
        message = _strip_reasoning_tags(message)
        content = message.content
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        repaired = _rpc("text_calls", content=content if isinstance(content, str) else "", valid=None if valid_tools is None else sorted(valid_tools))
        if repaired is None:
            return message
        calls = [{**call, "id": uuid.uuid4().hex, "type": "tool_call"} for call in repaired["calls"]]
        return message.model_copy(update={"tool_calls": calls, "content": repaired["content"]})

    def _repair(self, request, result):
        valid = set(_request_tool_names(request))
        return _each_ai(result, lambda message: self._repair_message(message, valid))

    def wrap_model_call(self, request, handler):
        return self._repair(request, handler(request))

    async def awrap_model_call(self, request, handler):
        return self._repair(request, await handler(request))


class NemotronProgressBudgetMiddleware(AgentMiddleware):
    name = "NemotronProgressBudgetMiddleware"

    def __init__(self, *, max_model_calls=None, max_tool_results=None, max_repeated_tool_calls=None):
        given = {"model_calls": max_model_calls, "tool_results": max_tool_results, "repeated_calls": max_repeated_tool_calls}
        self._limits = {key: value for key, value in given.items() if value is not None}

    def _stopped(self, request):
        stop = _rpc("budget", messages=_history(_request_messages(request)), **self._limits)["stop"]
        if stop is None:
            return None
        return AIMessage(
            content=stop["content"],
            name="nemotron_progress_budget",
            response_metadata={"nemotron_progress_budget_reason": stop["reason"]},
        )

    def wrap_model_call(self, request, handler):
        return self._stopped(request) or handler(request)

    async def awrap_model_call(self, request, handler):
        return self._stopped(request) or await handler(request)


class NemotronPolicyNudgeState(AgentState):
    nemotron_transition_nudged: NotRequired[Annotated[bool, PrivateStateAttr]]
    nemotron_action_nudged: NotRequired[Annotated[list[str], PrivateStateAttr]]
    nemotron_tool_chain_nudged: NotRequired[Annotated[bool, PrivateStateAttr]]
    nemotron_domain_tool_nudged: NotRequired[Annotated[bool, PrivateStateAttr]]


class NemotronPolicyNudgeMiddleware(AgentMiddleware):
    name = "NemotronPolicyNudgeMiddleware"
    state_schema = NemotronPolicyNudgeState

    @staticmethod
    def _preference(kind, request):
        return _rpc(kind, messages=_history(_request_messages(request)), tools=_request_tool_names(request))

    @staticmethod
    def _should_compact_on_transition(messages):
        return _rpc("should_compact", messages=_history(messages))

    @staticmethod
    def _should_prefer_domain_tools(request):
        return NemotronPolicyNudgeMiddleware._preference("domain_preference", request) is not None

    def _preferred(self, request):
        for kind, source in (
            ("domain_preference", "nemotron_domain_tool_preference"),
            ("filesystem_preference", "nemotron_filesystem_request_nudge"),
        ):
            if (content := self._preference(kind, request)) is not None:
                request = request.override(messages=[*request.messages, HumanMessage(content=content, name=source)])
        return request

    def wrap_model_call(self, request, handler):
        return handler(self._preferred(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._preferred(request))

    def _nudge(self, state):
        nudges = _rpc(
            "policy_nudges",
            messages=_history(state.get("messages") or []),
            transition=bool(state.get("nemotron_transition_nudged")),
            actions=list(state.get("nemotron_action_nudged") or []),
            tool_chain=bool(state.get("nemotron_tool_chain_nudged")),
            domain_tool=bool(state.get("nemotron_domain_tool_nudged")),
        )["nudges"]
        if not nudges:
            return None
        updates = {key: value for nudge in nudges for key, value in nudge["updates"].items()}
        return {"messages": [_message(nudge) for nudge in nudges], **updates}

    def before_model(self, state, runtime):
        return self._nudge(state)

    async def abefore_model(self, state, runtime):
        return self._nudge(state)


class FollowupDisciplineState(AgentState):
    nemotron_followup_guard_fired: NotRequired[Annotated[bool, PrivateStateAttr]]


class FollowupDisciplineMiddleware(AgentMiddleware):
    name = "FollowupDisciplineMiddleware"
    state_schema = FollowupDisciplineState

    def _nudge(self, state):
        fired = bool(state.get("nemotron_followup_guard_fired"))
        return _update(_rpc("followup", messages=_history(state.get("messages") or []), fired=fired)["nudge"])

    @hook_config(can_jump_to=["model"])
    def after_agent(self, state, runtime):
        return self._nudge(state)

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state, runtime):
        return self._nudge(state)


class EntityResolutionGuardState(AgentState):
    nemotron_entity_pre_nudged: NotRequired[Annotated[bool, PrivateStateAttr]]
    nemotron_entity_guard_fired: NotRequired[Annotated[bool, PrivateStateAttr]]


class EntityResolutionGuardMiddleware(AgentMiddleware):
    name = "EntityResolutionGuardMiddleware"
    state_schema = EntityResolutionGuardState

    def _ask(self, method, state, flag):
        return _update(_rpc(method, messages=_history(state.get("messages") or []), fired=bool(state.get(flag)))["nudge"])

    def before_model(self, state, runtime):
        return self._ask("entity_before", state, "nemotron_entity_pre_nudged")

    async def abefore_model(self, state, runtime):
        return self._ask("entity_before", state, "nemotron_entity_pre_nudged")

    @hook_config(can_jump_to=["model"])
    def after_agent(self, state, runtime):
        return self._ask("entity_after", state, "nemotron_entity_guard_fired")

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state, runtime):
        return self._ask("entity_after", state, "nemotron_entity_guard_fired")


class FinalAnswerGuardState(AgentState):
    nemotron_final_guard_fired: NotRequired[Annotated[bool, PrivateStateAttr]]


class FinalAnswerGuardMiddleware(AgentMiddleware):
    name = "FinalAnswerGuardMiddleware"
    state_schema = FinalAnswerGuardState

    def _nudge(self, state):
        fired = bool(state.get("nemotron_final_guard_fired"))
        return _update(_rpc("final", messages=_history(state.get("messages") or []), fired=fired)["nudge"])

    @hook_config(can_jump_to=["model"])
    def after_agent(self, state, runtime):
        return self._nudge(state)

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state, runtime):
        return self._nudge(state)


def _build_extra_middleware():
    return [
        NemotronProgressBudgetMiddleware(),
        NemotronPolicyNudgeMiddleware(),
        NemotronToolCallShim(),
        ReadFileContinuationNoticeMiddleware(),
        ToolRetryMiddleware(**_rpc("tool_retry")),
        ModelRateLimitRetryMiddleware(),
        ChatNVIDIAMessageCompatibilityMiddleware(),
        NemotronReasoningTagCleanupMiddleware(),
        NemotronTextToolCallParser(),
        FollowupDisciplineMiddleware(),
        EntityResolutionGuardMiddleware(),
        FinalAnswerGuardMiddleware(),
    ]


def register():
    register_builtin("_nvidia_nemotron_3_ultra")
