"""`deepagents.middleware.summarization`, answered by Blood. Declarations and marshalling only.

Blood decides what is summarized, saved and sent. The methods upstream names are here because its tests call and
replace them: each asks Blood, and Blood calls them back when it wants that step done.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import inspect
import json
import warnings
from collections.abc import Callable, Mapping
from typing import Annotated, Any, ClassVar, NotRequired, TypedDict

from langchain.agents.middleware.internal_call_transformer import _internal_call_metadata
from langchain.agents.middleware.summarization import DEFAULT_SUMMARY_PROMPT  # noqa: F401
from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ExtendedModelResponse,
    PrivateStateAttr,
    TracePolicy,
    omit_payload,
)
from langchain.chat_models import BaseChatModel, init_chat_model
from langchain.tools import ToolRuntime  # noqa: TC002  # StructuredTool reads the annotation
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables.base import coerce_to_runnable
from langchain_core.runnables.config import ensure_config, merge_configs, var_child_runnable_config
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.constants import TAG_NOSTREAM
from langgraph.types import Command
from pydantic import BaseModel

import deepagents._agent as _agent
from deepagents import _blood, _stubs
from deepagents.backends.composite import CompositeBackend

_blood.raises(ContextOverflowError)

SUMMARIZATION_EVENT_KEY = "_summarization_event"
SUMMARIZATION_SESSION_ID_KEY = "_summarization_session_id"
_SUMMARY_CONFIG: dict[str, Any] = {
    "metadata": {"lc_source": "summarization", **_internal_call_metadata()},
    "tags": [TAG_NOSTREAM],
}
_AGENT_CALL: contextvars.ContextVar[tuple[Any, Callable[[Any], Any]] | None] = contextvars.ContextVar(
    "deepagents_summarized_agent_call", default=None
)


class CompactConversationSchema(BaseModel):
    """Input schema for the `compact_conversation` tool."""


class SummarizationEvent(TypedDict):
    cutoff_index: int
    cutoff_message_id: NotRequired[str | None]
    summary_message: HumanMessage
    file_path: str | None
    created_at_index: NotRequired[int]


class TriggerClause(TypedDict, total=False):
    tokens: int
    messages: int
    fraction: float


class TruncateArgsSettings(TypedDict, total=False):
    trigger: Any
    keep: Any
    max_length: int
    truncation_text: str


class SummarizationState(AgentState):
    _summarization_event: Annotated[NotRequired[SummarizationEvent | None], PrivateStateAttr]
    _summarization_session_id: Annotated[NotRequired[str | None], PrivateStateAttr]


class SummarizationDefaults(TypedDict):
    trigger: Any
    keep: Any
    truncate_args_settings: TruncateArgsSettings


def _ask(name: str, *, host: _blood.Host | None = None, **params: Any) -> Any:
    return _blood.call(f"middleware.summarization.{name}", host=host, **params)


async def _aask(name: str, *, host: _blood.Host | None = None, **params: Any) -> Any:
    return await _blood.acall(f"middleware.summarization.{name}", host=host, **params)


def _profile(model: Any) -> Any:
    profile = getattr(model, "profile", None)
    value = profile.get("max_input_tokens") if isinstance(profile, Mapping) else None
    return value if isinstance(value, (bool, int, float, str)) else None


def _tool_spec(tool: Any) -> dict[str, Any]:
    """A tool with the dictionary its size is counted from, as `count_tokens_approximately` builds it."""
    if isinstance(tool, dict):
        definition = tool
    else:
        schema = tool.tool_call_schema
        parameters = dict(schema) if isinstance(schema, dict) else schema.model_json_schema()
        parameters.pop("title", None)
        parameters.pop("description", None)
        definition = {"name": tool.name, "description": tool.description, "parameters": parameters}
    return {"name": str(definition.get("name", "")), "definition": json.dumps(definition, default=str)}


class _Messages:
    """The messages of one request. Blood answers `{"ref": i}` for one it did not change."""

    def __init__(self, messages: list[Any], extra: list[Any] | None = None, host: _blood.Host | None = None) -> None:
        self.host = host or _blood.Host()
        self.wire = _agent.Wire(self.host)
        self.originals = [*messages, *(extra or [])]
        self.count = len(messages)

    def dump(self, message: Any) -> dict[str, Any]:
        if isinstance(message, BaseMessage):
            return self.wire.dump(message)
        content, key, kwargs = (getattr(message, a, None) for a in ("content", "id", "additional_kwargs"))
        return {
            "type": "human",
            "content": content if isinstance(content, str) else "",
            "id": key if isinstance(key, str) else None,
            "additional_kwargs": kwargs if isinstance(kwargs, dict) else {},
        }

    def dumps(self) -> list[dict[str, Any]]:
        return [self.dump(m) for m in self.originals[: self.count]]

    def restore(self, items: list[dict[str, Any]]) -> list[Any]:
        return [self.originals[i["ref"]] if "ref" in i else self.wire.load(i) for i in items]

    def event(self, event: Any) -> dict[str, Any] | None:
        if event is None:
            return None
        if not isinstance(event, Mapping):
            return {}
        out = {k: event[k] for k in ("cutoff_index", "cutoff_message_id", "created_at_index") if k in event}
        if "summary_message" in event:
            out["summary_message"] = self.dump(event["summary_message"])
        return {k: v if v is None or isinstance(v, (str, int, dict)) else None for k, v in out.items()}


def _summary_of(event: Any) -> list[Any]:
    return [event["summary_message"]] if isinstance(event, Mapping) and "summary_message" in event else []


class _Helper:
    """What upstream keeps on the LangChain middleware it delegates to."""

    def __init__(
        self,
        owner: Any,
        model: Any,
        *,
        trigger: Any,
        keep: Any,
        token_counter: Callable[..., int],
        summary_prompt: str | None,
        trim_tokens_to_summarize: int | None,
        summarizer: Any,
        history_path_prefix: bool,
        deprecated: dict[str, Any],
    ) -> None:
        self.owner = owner
        self.model = init_chat_model(model) if isinstance(model, str) else model
        decided = _ask(
            "init",
            trigger=_tag(trigger),
            keep=list(keep),
            deprecated=deprecated,
            has_history_path_prefix=history_path_prefix,
            max_input_tokens=_profile(self.model),
        )
        for message in decided["warnings"]:
            warnings.warn(message, DeprecationWarning, stacklevel=3)
        self.trigger = _untag(decided["trigger"], trigger)
        self.keep = tuple(decided["keep"])
        self._trigger_clauses = decided["clauses"]
        self.token_counter = token_counter
        self._partial_token_counter = token_counter
        self.summary_prompt = summary_prompt if summary_prompt is not None else _ask("default_prompt")
        self.trim_tokens_to_summarize = trim_tokens_to_summarize
        if isinstance(summarizer, str):
            summarizer = init_chat_model(summarizer)
        self._summary_chat_model = self.model
        self._summary_model = self.model
        self.summarizer = None
        if isinstance(summarizer, BaseChatModel):
            self._summary_chat_model = self._summary_model = summarizer
        elif summarizer is not None:
            self.summarizer = coerce_to_runnable(summarizer)

    def _trim_messages_for_summary(self, messages: list[Any]) -> list[Any]:
        sent = _Messages(messages)
        sent.host.operations = self.owner._operations(sent)
        items = _ask("trim", host=sent.host, config=self.owner._config(), messages=sent.dumps())
        return sent.restore(items)

    async def _atrim(self, messages: list[Any]) -> list[Any]:
        return self._trim_messages_for_summary(messages)

    def _create_summary(self, messages: list[Any]) -> str:
        trimmed = self._trim_messages_for_summary(messages) if messages else []
        sent = _Messages(trimmed)
        sent.host.operations = self.owner._operations(sent)
        return _ask(
            "lc_summary", host=sent.host, config=self.owner._config(), messages=sent.dumps(), original=len(messages)
        )

    async def _acreate_summary(self, messages: list[Any]) -> str:
        trimmed = self._trim_messages_for_summary(messages) if messages else []
        sent = _Messages(trimmed)
        sent.host.operations = self.owner._operations(sent, is_async=True)
        return await _aask(
            "lc_summary", host=sent.host, config=self.owner._config(), messages=sent.dumps(), original=len(messages)
        )


def _tag(trigger: Any) -> Any:
    if trigger is None:
        return None
    if isinstance(trigger, Mapping):
        return {"map": dict(trigger)}
    if isinstance(trigger, tuple):
        kind, value = trigger
        return {"tuple": [kind, value]}
    if isinstance(trigger, list):
        return {"list": [_tag(item) if isinstance(item, (Mapping, tuple)) else {"other": str(type(item))} for item in trigger]}
    return {"other": str(type(trigger))}


def _untag(decided: Any, given: Any) -> Any:
    """The trigger the caller gave, or the one Blood made of a deprecated argument."""
    if given is None and decided is not None:
        return tuple(decided["tuple"])
    if isinstance(given, Mapping):
        return dict(given)
    if isinstance(given, list):
        return [dict(i) if isinstance(i, Mapping) else i for i in given]
    return given


def _token_counter_accepts_tools(counter: Callable[..., Any]) -> bool | None:
    try:
        parameters = [[p.name, p.kind.name] for p in inspect.signature(counter).parameters.values()]
    except (TypeError, ValueError):
        parameters = None
    return _ask("accepts_tools", parameters=parameters)


def _upload_response_error(responses: list[Any]) -> str | None:
    return _ask("upload_error", responses=[{"error": None if r.error is None else str(r.error)} for r in responses])


def compute_summarization_defaults(model: BaseChatModel) -> SummarizationDefaults:
    decided = _ask("defaults", max_input_tokens=_profile(model))
    return {
        "trigger": tuple(decided["trigger"]),
        "keep": tuple(decided["keep"]),
        "truncate_args_settings": {"trigger": None},
    }


class _DeepAgentsSummarizationMiddleware(AgentMiddleware):
    """Summarization middleware with backend for conversation history offloading."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = SummarizationState
    serialized_name: ClassVar[str] = "SummarizationMiddleware"

    @property
    def name(self) -> str:
        return _blood.call(
            "profiles.harness.summarization_name",
            is_base=type(self) is _DeepAgentsSummarizationMiddleware,
            class_name=type(self).__name__,
        )

    def __init__(
        self,
        model: str | BaseChatModel,
        *,
        backend: Any,
        trigger: Any = None,
        keep: Any = ("messages", 20),
        token_counter: Callable[..., int] = count_tokens_approximately,
        summary_prompt: str | None = None,
        trim_tokens_to_summarize: int | None = 4000,
        truncate_args_settings: TruncateArgsSettings | None = None,
        summarizer: Any = None,
        reuse_agent_prompt: bool = True,
        **deprecated_kwargs: Any,
    ) -> None:
        self._lc_helper = _Helper(
            self,
            model,
            trigger=trigger,
            keep=keep,
            token_counter=token_counter,
            summary_prompt=summary_prompt,
            trim_tokens_to_summarize=trim_tokens_to_summarize,
            summarizer=summarizer,
            history_path_prefix="history_path_prefix" in deprecated_kwargs,
            deprecated=deprecated_kwargs,
        )
        self._reuse_agent_prompt = reuse_agent_prompt and summarizer is None
        self._counter_accepts_tools = _token_counter_accepts_tools(token_counter)
        self._backend = backend
        self._artifacts_root = backend.artifacts_root if isinstance(backend, CompositeBackend) else "/"
        self._history_path_prefix = f"{self._artifacts_root.rstrip('/')}/conversation_history"
        decided = _ask(
            "truncate_settings",
            truncate={k: list(v) if isinstance(v, tuple) else v for k, v in (truncate_args_settings or {}).items()},
        )
        self._truncate_args_trigger = None if decided["trigger"] is None else tuple(decided["trigger"])
        self._truncate_args_keep = tuple(decided["keep"])
        self._max_arg_length = decided["max_length"]
        self._truncation_text = decided["truncation_text"]

    @property
    def model(self) -> BaseChatModel:
        return self._lc_helper.model

    @property
    def token_counter(self) -> Callable[..., int]:
        return self._lc_helper.token_counter

    def _config(self) -> dict[str, Any]:
        lc = self._lc_helper
        params = lc.model._get_ls_params() if hasattr(lc.model, "_get_ls_params") else {}  # noqa: SLF001
        provider = params.get("ls_provider") if isinstance(params, Mapping) else None
        llm_type = getattr(lc.model, "_llm_type", "")
        return {
            "clauses": lc._trigger_clauses,
            "keep": list(lc.keep),
            "summary_prompt": lc.summary_prompt,
            "trim_tokens": lc.trim_tokens_to_summarize,
            "has_summarizer": lc.summarizer is not None,
            "max_input_tokens": _profile(lc.model),
            "ls_provider": provider if isinstance(provider, str) else None,
            "llm_type": llm_type if isinstance(llm_type, str) else "",
            "truncate": {
                "trigger": None if self._truncate_args_trigger is None else list(self._truncate_args_trigger),
                "keep": list(self._truncate_args_keep),
                "max_length": self._max_arg_length,
                "truncation_text": self._truncation_text,
            },
            "custom_partition": self._overrides("_partition_messages"),
            "artifacts_root": self._artifacts_root,
            "reuse_agent_prompt": self._reuse_agent_prompt,
            "counts_tools": self._counter_accepts_tools,
            "custom_counter": lc.token_counter is not count_tokens_approximately,
        }

    def _facts(self, request: Any) -> dict[str, Any]:
        agent, summary = request.model, self.model
        names = [getattr(m, "model_name", None) or getattr(m, "model", None) for m in (agent, summary)]
        attributes = {}
        for key in ("max_tokens", "max_completion_tokens", "max_output_tokens", "thinking"):
            value = getattr(agent, key, None)
            if isinstance(value, (bool, int, dict)):
                attributes[key] = value
        profile = getattr(agent, "profile", None)
        limit = profile.get("max_input_tokens") if isinstance(profile, dict) else None
        return {
            "max_input_tokens": limit if isinstance(limit, (bool, int, float, str)) else None,
            "attributes": attributes,
            "identical": agent is summary,
            "same_type": type(agent) is type(summary),
            "names": [n if n is None or isinstance(n, str) else f"object {id(n)}" for n in names],
            "has_response_format": request.response_format is not None,
        }

    def _request_value(self, sent: _Messages, request: Any) -> dict[str, Any]:
        system = request.system_message
        return {
            "messages": [sent.dump(m) for m in request.messages],
            "system": None if system is None else sent.dump(system),
            "tools": [_tool_spec(t) for t in request.tools or []],
            "tool_choice": sent.wire.encode(request.tool_choice),
            "settings": sent.wire.encode(request.model_settings) if request.model_settings else None,
        }

    def _operations(
        self, sent: _Messages, *, is_async: bool = False, **extra: Callable[..., Any]
    ) -> dict[str, Callable[..., Any]]:
        """What Blood may ask for while it works on `sent`."""
        backend = self._backend

        def counter(params: dict[str, Any], _next: Any) -> int:
            messages = sent.restore(params["messages"])
            if params["partial"]:
                return self._lc_helper._partial_token_counter(messages)
            if params["tools"]:
                return self.token_counter(messages, tools=extra.get("tools", lambda: [])())
            return self.token_counter(messages)

        def written(result: Any) -> dict[str, Any]:
            if result is None:
                return {"none": True}
            path = getattr(result, "path", None)
            return {
                "error": str(result.error) if result.error else None,
                "path": path if isinstance(path, str) else None,
            }

        def downloaded(responses: list[Any]) -> list[dict[str, Any]]:
            return [
                {
                    "content": None if r.content is None else base64.b64encode(r.content).decode(),
                    "error": None if r.error is None else str(r.error),
                }
                for r in responses
            ]

        def uploaded(responses: list[Any]) -> list[dict[str, Any]]:
            return [{"error": None if r.error is None else str(r.error)} for r in responses]

        def run(method: str, convert: Callable[[Any], Any], *args: Any) -> Any:
            if is_async:

                async def later() -> Any:
                    return convert(await getattr(backend, f"a{method}")(*args))

                return later()
            return convert(getattr(backend, method)(*args))

        def upload(params: list[dict[str, Any]], _next: Any) -> Any:
            files = [(f["path"], base64.b64decode(f["content"])) for f in params]
            return run("upload_files", uploaded, files)

        def generate(prompt: str, _next: Any) -> Any:
            if is_async:

                async def later() -> Any:
                    return (await self._lc_helper._summary_model.ainvoke(prompt, config=_SUMMARY_CONFIG)).text

                return later()
            return self._lc_helper._summary_model.invoke(prompt, config=_SUMMARY_CONFIG).text

        def custom(params: list[dict[str, Any]], _next: Any) -> Any:
            messages = sent.restore(params)
            if is_async:
                return self._lc_helper.summarizer.ainvoke(messages, config=_SUMMARY_CONFIG)
            return self._lc_helper.summarizer.invoke(messages, config=_SUMMARY_CONFIG)

        def messages_of(params: dict[str, Any]) -> list[Any]:
            return sent.restore(params["messages"])

        def cutoff(params: dict[str, Any], _next: Any) -> int:
            return self._determine_cutoff_index(messages_of(params))

        def partition(params: dict[str, Any], _next: Any) -> int:
            return len(self._partition_messages(messages_of(params), params["cutoff"])[0])

        def offload_media(params: dict[str, Any], _next: Any) -> Any:
            messages = messages_of(params)

            def reply(done: tuple[list[Any], int]) -> dict[str, Any]:
                if done[0] is messages:
                    return {"messages": None}
                return {"messages": [sent.dump(m) for m in done[0]], "failed": done[1]}

            if is_async:

                async def later() -> Any:
                    return reply(await self._aoffload_inline_media(backend, messages))

                return later()
            return reply(self._offload_inline_media(backend, messages))

        def offload(params: dict[str, Any], _next: Any) -> Any:
            method = self._aoffload_to_backend if is_async else self._offload_to_backend
            return method(backend, messages_of(params), params["session_id"], create=params["create"])

        def sharing(params: dict[str, Any]) -> Any:
            if params["agent"] is None:
                return None
            request = extra["agent"]().override(messages=sent.restore(params["agent"]))
            return _AGENT_CALL.set((request, extra["handler"]))

        def summarize(params: dict[str, Any], _next: Any) -> Any:
            if is_async:

                async def later() -> Any:
                    token = sharing(params)
                    try:
                        return await self._acreate_summary(messages_of(params))
                    finally:
                        if token is not None:
                            _AGENT_CALL.reset(token)

                return later()
            token = sharing(params)
            try:
                return self._create_summary(messages_of(params))
            finally:
                if token is not None:
                    _AGENT_CALL.reset(token)

        async def both(params: dict[str, Any], _next: Any) -> dict[str, Any]:
            token = sharing(params)
            try:
                file_path, summary = await asyncio.gather(
                    self._aoffload_to_backend(
                        backend, messages_of(params), params["session_id"], create=params["create"]
                    ),
                    self._acreate_summary(messages_of(params)),
                )
            finally:
                if token is not None:
                    _AGENT_CALL.reset(token)
            return {"file_path": file_path, "summary": summary}

        def lc_summary(params: list[dict[str, Any]], _next: Any) -> Any:
            method = self._lc_helper._acreate_summary if is_async else self._lc_helper._create_summary
            return method(sent.restore(params))

        def warn(message: str, _next: Any) -> None:
            warnings.warn(message, stacklevel=2)

        return {
            "counter": counter,
            "backend.write": lambda p, _n: run("write", written, p["path"], p["content"]),
            "backend.edit": lambda p, _n: run("edit", written, p["path"], p["old_string"], p["new_string"]),
            "backend.download": lambda p, _n: run("download_files", downloaded, p),
            "backend.upload": upload,
            "summary.generate": generate,
            "summary.custom": custom,
            "step.determine_cutoff": cutoff,
            "step.partition": partition,
            "step.offload_media": offload_media,
            "step.offload": offload,
            "step.summarize": summarize,
            "step.both": both,
            "step.lc_summary": lc_summary,
            "step.warn": warn,
        }

    # Upstream's methods.

    def _helper(self, name: str, messages: list[Any], **params: Any) -> tuple[Any, _Messages]:
        sent = _Messages(messages)
        sent.host.operations = self._operations(sent)
        return _ask(name, host=sent.host, config=self._config(), messages=sent.dumps(), **params), sent

    async def _ahelper(self, name: str, messages: list[Any], **params: Any) -> tuple[Any, _Messages]:
        sent = _Messages(messages)
        sent.host.operations = self._operations(sent, is_async=True)
        reply = await _aask(name, host=sent.host, config=self._config(), messages=sent.dumps(), **params)
        return reply, sent

    def _count_tokens(self, messages: list[Any], system_message: Any, tools: list[Any] | None) -> int:
        sent = _Messages(messages)
        sent.host.operations = self._operations(sent, tools=lambda: tools)
        return _ask(
            "count_tokens",
            host=sent.host,
            config=self._config(),
            messages=sent.dumps(),
            system=None if system_message is None else sent.dump(system_message),
            tools=[_tool_spec(t) for t in tools or []],
        )

    def _determine_cutoff_index(self, messages: list[Any]) -> int:
        return self._helper("determine_cutoff", messages)[0]

    def _get_profile_limits(self) -> int | None:
        return _ask("profile_limit", max_input_tokens=_profile(self.model))

    def _overrides(self, method: str) -> bool:
        """Whether a subclass or a patch replaced `method`, so that Blood must call it instead of doing the step."""
        return method in self.__dict__ or getattr(type(self), method) is not _METHODS[method]

    def _partition_messages(self, messages: list[Any], cutoff_index: int) -> tuple[list[Any], list[Any]]:
        split = _ask("partition", count=len(messages), cutoff=cutoff_index)
        return messages[:split], messages[split:]

    @staticmethod
    def _apply_event_to_messages(messages: list[Any], event: Any) -> list[Any]:
        sent = _Messages(messages, _summary_of(event))
        items = _ask("apply_event", messages=sent.dumps(), event=sent.event(event))
        return sent.restore(items)

    @staticmethod
    def _compute_state_cutoff(event: Any, effective_cutoff: int, messages: list[Any] | None = None) -> int:
        sent = _Messages(messages or [], _summary_of(event))
        return _ask(
            "state_cutoff",
            event=sent.event(event),
            effective=effective_cutoff,
            messages=None if messages is None else sent.dumps(),
        )

    def _offload_inline_media(self, backend: Any, messages: list[Any]) -> tuple[list[Any], int]:
        reply, sent = self._with_backend(backend)._helper("offload_media", messages)
        if reply["messages"] is None:
            return messages, 0
        return sent.restore(reply["messages"]), reply["failed"]

    async def _aoffload_inline_media(self, backend: Any, messages: list[Any]) -> tuple[list[Any], int]:
        reply, sent = await self._with_backend(backend)._ahelper("offload_media", messages)
        if reply["messages"] is None:
            return messages, 0
        return sent.restore(reply["messages"]), reply["failed"]

    def _with_backend(self, backend: Any) -> _DeepAgentsSummarizationMiddleware:
        if backend is not self._backend:
            msg = "only the middleware's own backend crosses to Blood"
            raise _blood.NotPortedError(msg)
        return self

    def _offload_to_backend(
        self, backend: Any, messages: list[Any], session_id: str, *, create: bool = False
    ) -> str | None:
        return self._with_backend(backend)._helper("offload", messages, session_id=session_id, create=create)[0]

    async def _aoffload_to_backend(
        self, backend: Any, messages: list[Any], session_id: str, *, create: bool = False
    ) -> str | None:
        reply = await self._with_backend(backend)._ahelper("offload", messages, session_id=session_id, create=create)
        return reply[0]

    def _summary_call(self, messages: list[Any], *, is_async: bool) -> tuple[_Messages, dict[str, Any]]:
        """The params of `create_summary`, with the agent's request when the summary may continue it."""
        sent = _Messages(messages)
        params: dict[str, Any] = {"config": self._config()}
        operations = self._operations(sent, is_async=is_async)
        lc_summary = operations["step.lc_summary"]
        if (call := _AGENT_CALL.get()) is not None:
            request, handler = call
            agent = _Messages(list(request.messages), host=sent.host)
            params["agent"] = {"request": self._request_value(agent, request), "facts": self._facts(request)}
            # Until Blood gives up on the agent's prompt, the messages it names are the request's.
            operations = self._operations(agent, is_async=is_async, tools=lambda: request.tools)
            operations["handler"] = self._handler(agent, request, handler, {}, is_async=is_async)
            operations["step.lc_summary"] = lc_summary
        sent.host.operations = operations
        params["messages"] = sent.dumps()
        return sent, params

    def _create_summary(self, messages_to_summarize: list[Any]) -> str:
        sent, params = self._summary_call(messages_to_summarize, is_async=False)
        return _ask("create_summary", host=sent.host, **params)

    async def _acreate_summary(self, messages_to_summarize: list[Any]) -> str:
        sent, params = self._summary_call(messages_to_summarize, is_async=True)
        return await _aask("create_summary", host=sent.host, **params)

    def _handler(
        self,
        sent: _Messages,
        request: Any,
        handler: Callable[[Any], Any],
        responses: dict[int, Any],
        *,
        is_async: bool,
    ) -> Callable[..., Any]:
        """The operation that runs the agent's model handler."""

        def override(params: dict[str, Any]) -> Any:
            changes: dict[str, Any] = {"messages": sent.restore(params["messages"])}
            if params["settings"] is not None:
                changes["model_settings"] = sent.wire.decode(params["settings"])
            return request.override(**changes)

        def answered(response: Any) -> dict[str, Any]:
            key = len(responses)
            responses[key] = response
            inner = response.model_response if isinstance(response, ExtendedModelResponse) else response
            result = [inner] if isinstance(inner, AIMessage) else inner.result
            return {"id": key, "messages": [sent.dump(m) for m in result]}

        def tagged() -> Any:
            return var_child_runnable_config.set(merge_configs(ensure_config(), _SUMMARY_CONFIG))

        def run(params: dict[str, Any], _next: Any) -> Any:
            if is_async:

                async def later() -> Any:
                    token = tagged() if params["summary"] else None
                    try:
                        return answered(await handler(override(params)))
                    finally:
                        if token is not None:
                            var_child_runnable_config.reset(token)

                return later()
            token = tagged() if params["summary"] else None
            try:
                return answered(handler(override(params)))
            finally:
                if token is not None:
                    var_child_runnable_config.reset(token)

        return run

    def _wrap_call(
        self, request: Any, handler: Callable[[Any], Any], *, is_async: bool
    ) -> tuple[_Messages, dict[str, Any], dict[int, Any]]:
        sent = _Messages(list(request.messages))
        responses: dict[int, Any] = {}
        operations = self._operations(
            sent,
            is_async=is_async,
            tools=lambda: request.tools,
            agent=lambda: request,
            handler=handler,
        )
        operations["handler"] = self._handler(sent, request, handler, responses, is_async=is_async)
        sent.host.operations = operations
        state = request.state
        event = state.get(SUMMARIZATION_EVENT_KEY)
        session = state.get(SUMMARIZATION_SESSION_ID_KEY)
        params = {
            "config": self._config(),
            "request": self._request_value(sent, request),
            "facts": self._facts(request),
            "event": sent.event(event),
            "session_id": session if isinstance(session, str) else None,
            "state_messages": [sent.dump(m) for m in state.get("messages", [])],
            "is_async": is_async,
        }
        return sent, params, responses

    def _wrapped(self, sent: _Messages, reply: dict[str, Any], responses: dict[int, Any]) -> Any:
        response = responses[reply["response"]]
        update: dict[str, Any] = {}
        if (event := reply["event"]) is not None:
            event["summary_message"] = sent.restore([event["summary_message"]])[0]
            update = {SUMMARIZATION_EVENT_KEY: event, SUMMARIZATION_SESSION_ID_KEY: reply["session_id"]}
        if reply["replacements"]:
            update["messages"] = sent.restore(reply["replacements"])
        if not update:
            return response
        return ExtendedModelResponse(model_response=response, command=Command(update=update))

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        sent, params, responses = self._wrap_call(request, handler, is_async=False)
        return self._wrapped(sent, _ask("wrap", host=sent.host, **params), responses)

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        sent, params, responses = self._wrap_call(request, handler, is_async=True)
        return self._wrapped(sent, await _aask("wrap", host=sent.host, **params), responses)


SummarizationMiddleware = _DeepAgentsSummarizationMiddleware


_METHODS = {"_partition_messages": _DeepAgentsSummarizationMiddleware._partition_messages}


def create_summarization_middleware(
    model: BaseChatModel,
    backend: Any,
    *,
    summary_prompt: str | None = None,
    trim_tokens_to_summarize: int | None = None,
    token_counter: Callable[..., int] = count_tokens_approximately,
    summarizer: Any = None,
) -> _DeepAgentsSummarizationMiddleware:
    _ask("check_factory_model", is_chat_model=isinstance(model, BaseChatModel))
    defaults = compute_summarization_defaults(model)
    return SummarizationMiddleware(
        model=model,
        backend=backend,
        trigger=defaults["trigger"],
        keep=defaults["keep"],
        token_counter=token_counter,
        summary_prompt=summary_prompt,
        trim_tokens_to_summarize=trim_tokens_to_summarize,
        truncate_args_settings=defaults["truncate_args_settings"],
        summarizer=summarizer,
    )


def create_summarization_tool_middleware(
    model: str | BaseChatModel, backend: Any, *, system_prompt: str | None = None
) -> SummarizationToolMiddleware:
    if isinstance(model, str):
        from deepagents._models import resolve_model  # noqa: PLC0415

        model = resolve_model(model)
    summarization = create_summarization_middleware(model, backend)
    return SummarizationToolMiddleware(summarization, system_prompt=system_prompt)


class SummarizationToolMiddleware(AgentMiddleware):
    """Middleware that provides a `compact_conversation` tool for manual compaction."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = SummarizationState

    def __init__(
        self, summarization: _DeepAgentsSummarizationMiddleware, *, system_prompt: str | None = None
    ) -> None:
        _ask(
            "check_system_prompt",
            is_text=system_prompt is None or isinstance(system_prompt, str),
            type_name=type(system_prompt).__name__,
        )
        self._summarization = summarization
        self.system_prompt = system_prompt
        self.tools: list[BaseTool] = [self._create_compact_tool()]

    def _create_compact_tool(self) -> BaseTool:
        mw = self

        def sync_compact(runtime: ToolRuntime) -> Command:
            return mw._run_compact(runtime)

        async def async_compact(runtime: ToolRuntime) -> Command:
            return await mw._arun_compact(runtime)

        return StructuredTool.from_function(func=sync_compact, coroutine=async_compact, **_ask("tool"))

    def _is_eligible_for_compaction(self, messages: list[Any]) -> bool:
        return self._summarization._helper("eligible", messages)[0]

    def _compact_call(self, runtime: Any, *, is_async: bool) -> tuple[_Messages, dict[str, Any]]:
        summarization = self._summarization
        event = runtime.state.get(SUMMARIZATION_EVENT_KEY)
        session = runtime.state.get(SUMMARIZATION_SESSION_ID_KEY)
        sent = _Messages(list(runtime.state.get("messages", [])), _summary_of(event))
        operations = summarization._operations(sent, is_async=is_async)
        operations["step.eligible"] = lambda p, _n: self._is_eligible_for_compaction(sent.restore(p["messages"]))
        sent.host.operations = operations
        params = {
            "config": summarization._config(),
            "messages": sent.dumps(),
            "event": sent.event(event),
            "session_id": session if isinstance(session, str) else None,
            "tool_call_id": runtime.tool_call_id or "",
        }
        return sent, params

    def _command(self, sent: _Messages, reply: dict[str, Any]) -> Command:
        fields = {"content": reply["content"], "tool_call_id": reply["tool_call_id"]}
        if "status" in reply:
            fields["status"] = reply["status"]
        update: dict[str, Any] = {}
        if (event := reply.get("event")) is not None:
            event["summary_message"] = sent.restore([event["summary_message"]])[0]
            update = {SUMMARIZATION_EVENT_KEY: event, SUMMARIZATION_SESSION_ID_KEY: reply["session_id"]}
        update["messages"] = [ToolMessage(**fields)]
        return Command(update=update)

    def _run_compact(self, runtime: ToolRuntime) -> Command:
        sent, params = self._compact_call(runtime, is_async=False)
        return self._command(sent, _ask("compact", host=sent.host, **params))

    async def _arun_compact(self, runtime: ToolRuntime) -> Command:
        sent, params = self._compact_call(runtime, is_async=True)
        return self._command(sent, await _aask("compact", host=sent.host, **params))

    def _nudged(self, request: Any) -> Any:
        if self.system_prompt is None:
            return request
        sent = _Messages([])
        system = request.system_message
        raw = _ask("nudge", system=None if system is None else sent.dump(system), text=self.system_prompt)
        return request.override(system_message=sent.wire.load(raw))

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return handler(self._nudged(request))

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return await handler(self._nudged(request))


__getattr__ = _stubs.attribute(__name__, {"DEEPAGENTS_DEFAULT_SUMMARY_PROMPT": "middleware.summarization.default_prompt"})
