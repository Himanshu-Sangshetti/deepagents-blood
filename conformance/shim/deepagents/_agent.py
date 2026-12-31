"""Marshalling for the agent runtime in Blood: langchain's Python objects to JSON and back.

Blood runs the agent: the order of the hooks, the model and the tools, the state and its reducers, and every error
text. What Python keeps is the objects a test hands in. Their methods are called here when Blood asks, and their
results go back as JSON.
"""

from __future__ import annotations

import asyncio
import bisect
import collections
import contextlib
import copy
import functools
import inspect
import itertools
import json
import marshal
import math
import operator
import sys
import threading
import types
import typing
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import is_dataclass, replace
from types import SimpleNamespace
from typing import Annotated, Any, TypedDict

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse, OmitFromSchema, PrivateStateAttr, ToolCallRequest
from langchain.agents.structured_output import (
    AutoStrategy,
    MultipleStructuredOutputsError,
    OutputToolBinding,
    ProviderStrategy,
    StructuredOutputValidationError,
    ToolStrategy,
)
from langchain_core.exceptions import ModelRefusalError
from langchain_core.tracers._streaming import _StreamingCallbackHandler
from langchain.tools import InjectedState, InjectedStore, ToolRuntime
from langchain_core.messages import AIMessage, BaseMessage, BaseMessageChunk, message_chunk_to_message, messages_from_dict
from langchain_core.tools import BaseTool, InjectedToolArg, StructuredTool
from langchain_core.runnables.config import var_child_runnable_config
from langchain_core.tools import tool as as_tool
from langchain_core.tools.base import get_all_basemodel_annotations
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.runnables.graph import Graph
from langgraph._internal._config import ensure_config, get_async_callback_manager_for_config, get_callback_manager_for_config, merge_configs
from langgraph._internal._constants import (
    CONFIG_KEY_CHECKPOINT_ID,
    CONFIG_KEY_CHECKPOINT_NS,
    CONFIG_KEY_CHECKPOINTER,
    CONFIG_KEY_READ,
    CONFIG_KEY_RESUME_MAP,
    CONFIG_KEY_RESUMING,
    CONFIG_KEY_RUNTIME,
    CONFIG_KEY_SCRATCHPAD,
    CONFIG_KEY_SEND,
    CONFIG_KEY_STREAM,
    CONFIG_KEY_TASK_ID,
    CONFIG_KEY_THREAD_ID,
    RESUME,
    TASKS,
)
from langgraph._internal._fields import get_cached_annotated_keys, get_update_as_tuples
from langgraph._internal._runnable import ANY_TYPE, KWARGS_CONFIG_KEYS, VALID_KINDS
from langgraph._internal._scratchpad import PregelScratchpad
from langgraph._internal._typing import MISSING
from langgraph.channels.any_value import AnyValue
from langgraph.channels.binop import BinaryOperatorAggregate
from langgraph.channels.delta import DeltaChannel
from langgraph.channels.ephemeral_value import EphemeralValue
from langgraph.channels.last_value import LastValue
from langgraph.channels.topic import Topic
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.checkpoint.serde.types import _DeltaSnapshot
from langgraph.constants import START
from langgraph.errors import EmptyInputError, GraphInterrupt, GraphRecursionError, InvalidUpdateError, NodeCancelledError, ParentCommand
from langgraph.graph.message import _messages_delta_reducer, add_messages
from langgraph.graph.state import _get_channel
from langgraph.pregel._messages import StreamMessagesHandler
from langgraph.pregel.protocol import StreamProtocol
from langgraph.runtime import Runtime
from langgraph.types import Command, GraphOutput, Interrupt, Overwrite, PregelTask, Send, StateSnapshot
from pydantic import BaseModel, TypeAdapter, ValidationError

from deepagents import _blood, _stream

_blood.raises(EmptyInputError)
_blood.raises(MultipleStructuredOutputsError)
_blood.raises(StructuredOutputValidationError)
_blood.raises(ModelRefusalError)
_blood.raises(GraphInterrupt)
_blood.raises(GraphRecursionError)
_blood.raises(InvalidUpdateError)
_blood.raises(ParentCommand)

HOOKS = ("before_agent", "before_model", "after_model", "after_agent", "wrap_model_call", "wrap_tool_call")
JUMPING_HOOKS = ("before_agent", "before_model", "after_model", "after_agent")


def _async_name(hook: str) -> str:
    return f"a{hook}"


def _overrides(middleware: AgentMiddleware, method: str) -> bool:
    return getattr(type(middleware), method, None) is not getattr(AgentMiddleware, method, None)


SUMMARIZATION_EVENT = "_summarization_event"


def _is_utf8(text: str) -> bool:
    """Whether Blood can hold the text: Python also has lone surrogates."""
    try:
        return text.isascii() or bool(text.encode())
    except UnicodeEncodeError:
        return False


def load_message(raw: dict[str, Any]) -> BaseMessage:
    data = {k: v for k, v in raw.items() if not (raw.get("type") == "remove" and k == "content")}
    return messages_from_dict([{"type": raw["type"], "data": data}])[0]


def _holds_reference(raw: Any) -> bool:
    if isinstance(raw, dict):
        return "__host__" in raw or any(_holds_reference(v) for v in raw.values())
    return isinstance(raw, list) and any(_holds_reference(v) for v in raw)


def _copy(value: Any) -> Any:
    kind = type(value)
    if kind is dict:
        return {k: _copy(v) for k, v in value.items()}
    if kind is list:
        return [_copy(v) for v in value]
    return value


def _holds_number(value: Any) -> bool:
    if isinstance(value, (dict, list)):
        return any(map(_holds_number, value.values() if isinstance(value, dict) else value))
    return isinstance(value, (int, float))


def _exact(value: Any) -> bytes | None:
    """Bytes that also tell what `==` does not: the order of keys, and `1` from `True` and `1.0`.

    None for what a message from Blood never has.
    """
    try:
        return marshal.dumps(value, 2)
    except ValueError:
        return None


_set = object.__setattr__


class _Kept:
    """A message Blood sends once, as `load` read it."""

    def __init__(self, message: BaseMessage) -> None:
        self.kind = type(message)
        self.fields = message.__dict__
        self.fields_set = message.__pydantic_fields_set__
        self.extra = message.__pydantic_extra__
        self.nested = [(k, v) for k, v in self.fields.items() if isinstance(v, (dict, list))]
        self.exact = [(k, _exact(v)) for k, v in self.fields.items() if (v and isinstance(v, (dict, list))) or _holds_number(v)]

    def copy(self) -> BaseMessage:
        """What `BaseModel.__copy__` does, with nothing shared that can change."""
        fields = self.fields.copy()
        for key, value in self.nested:
            fields[key] = _copy(value) if value else type(value)()
        message = self.kind.__new__(self.kind)
        _set(message, "__dict__", fields)
        _set(message, "__pydantic_extra__", _copy(self.extra))
        _set(message, "__pydantic_fields_set__", self.fields_set.copy())
        _set(message, "__pydantic_private__", None)
        return message

    def same_exactly(self, fields: dict[str, Any]) -> bool:
        return all(_exact(fields[key]) == exact for key, exact in self.exact)

    def equals(self, message: BaseMessage) -> bool:
        if type(message) is not self.kind or message.__pydantic_extra__:
            return False
        try:
            return message.__dict__ == self.fields and self.same_exactly(message.__dict__)
        except Exception:  # noqa: BLE001  # An object that cannot be compared is not what Blood sent.
            return False


class _Copies:
    """One callback's own messages, by number: a list of them, and lists of what they hold, to compare in one go."""

    def __init__(self) -> None:
        self.messages: list[BaseMessage | None] = []
        self.fields: list[dict[str, Any] | None] = []
        self.extras: list[dict[str, Any] | None] = []

    def put(self, number: int, message: BaseMessage | None) -> None:
        self.messages[number:number + 1] = [message]
        self.fields[number:number + 1] = [message.__dict__ if message is not None else None]
        self.extras[number:number + 1] = [message.__pydantic_extra__ if message is not None else None]


class _Memory:
    """The messages of one run that Blood keeps, and the ways to copy them, to compare them and to name them."""

    def __init__(self) -> None:
        # None for a message that must be read anew each time, because it holds an object of the host's.
        self.kept: list[_Kept | None] = []
        self.fields: list[dict[str, Any] | None] = []
        self.extras: list[dict[str, Any] | None] = []
        self.by_id: dict[str, list[int]] = {}
        # The numbers that comparing the fields is not enough for.
        self.special: list[int] = []
        self.lock = threading.Lock()

    def grow(self, raw: list[dict[str, Any]], end: int, load: Callable[[dict[str, Any]], BaseMessage]) -> None:
        with self.lock:
            for number in range(len(self.kept), end):
                message = load(raw[number])
                plain = not (_holds_reference(raw[number]) or message.__pydantic_extra__ or message.__pydantic_private__)
                kept = _Kept(message) if plain else None
                if kept is None or kept.exact:
                    self.special.append(number)
                if plain and isinstance(message.id, str):
                    self.by_id.setdefault(message.id, []).append(number)
                self.fields.append(kept.fields if kept else None)
                self.extras.append(kept.extra if kept else None)
                self.kept.append(kept)

    def fill(self, copies: _Copies, end: int) -> None:
        for number in range(len(copies.messages), end):
            kept = self.kept[number]
            copies.put(number, kept.copy() if kept else None)

    def unchanged(self, copies: _Copies, first: int, end: int) -> bool:
        """Whether all these copies still hold what Blood sent, and none has to be read anew."""
        try:
            if copies.fields[first:end] != self.fields[first:end] or copies.extras[first:end] != self.extras[first:end]:
                return False
        except Exception:  # noqa: BLE001  # As in `_Kept.equals`.
            return False
        for number in self.special[bisect.bisect_left(self.special, first) : bisect.bisect_left(self.special, end)]:
            kept = self.kept[number]
            if kept is None or not kept.same_exactly(copies.fields[number]):
                return False
        return True

    def number(self, message: BaseMessage) -> int | None:
        numbers = self.by_id.get(message.id, ()) if isinstance(message.id, str) else ()
        return next((n for n in numbers if self.kept[n].equals(message)), None)

    def run(self, messages: list[Any], copies: _Copies) -> tuple[int, int] | None:
        """`[first, count]` for a whole conversation that is a run of these copies, untouched."""
        head = messages[0].id if messages else None
        for first in self.by_id.get(head, ()) if isinstance(head, str) else ():
            end = first + len(messages)
            own = copies.messages[first:end]
            if len(own) == len(messages) and all(map(operator.is_, own, messages)) and self.unchanged(copies, first, end):
                return first, len(messages)
        return None


def _loaded(module_name: str, attribute: str) -> type | None:
    """The class a module already loaded, without importing it: a model instance implies its module."""
    module = sys.modules.get(module_name)
    found = getattr(module, attribute, None) if module is not None else None
    return found if isinstance(found, type) else None


def _attribute(model: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(model, name, default)
    except Exception:  # noqa: BLE001  # A model property that fails says nothing.
        return default


class _StateAccess:
    """What `StateBackend` reaches in a run of LangGraph, over the state a host object was given."""

    def __init__(self, state: Callable[[], dict[str, Any]]) -> None:
        self.state = state
        self.sent: dict[str, dict[str, Any]] = {}

    def read(self, channel: str, _fresh: bool) -> Any:  # noqa: FBT001
        value = {**(self.state().get(channel) or {}), **self.sent.get(channel, {})}
        return {k: v for k, v in value.items() if v is not None}

    def send(self, writes: list[tuple[str, Any]]) -> None:
        for channel, update in writes:
            if channel != RESUME:
                self.sent.setdefault(channel, {}).update(update)

    @contextlib.contextmanager
    def within(self, config: dict[str, Any]) -> Any:
        configurable = {**config.get("configurable", {}), CONFIG_KEY_READ: self.read, CONFIG_KEY_SEND: self.send}
        token = var_child_runnable_config.set({**config, "configurable": configurable})
        try:
            yield {**config, "configurable": configurable}
        finally:
            var_child_runnable_config.reset(token)


class Wire:
    """One agent's objects, and the JSON they cross as."""

    def __init__(self, host: _blood.Host, specs: dict[int, dict[str, Any]] | None = None) -> None:
        self.host = host
        self.specs = specs or {}
        self.message_keys = {"messages"}
        self.own_tools: dict[str, BaseTool] = {}
        self.memory = _Memory()
        self.formats: dict[int, tuple[Any, dict[str, Any]]] = {}

    def fork(self) -> Wire:
        wire = Wire(self.host.fork(), self.specs.copy())
        wire.message_keys = set(self.message_keys)
        return wire

    def encode(self, value: Any) -> Any:
        """JSON that `decode` turns back into an equal value of the same types. What JSON would change is kept here."""
        kind = type(value)
        if value is None or kind in (bool, int) or (kind is float and math.isfinite(value)):
            return value
        if kind is str and _is_utf8(value):
            return value
        if kind is list:
            return [self.encode(v) for v in value]
        if kind is dict and "__host__" not in value and all(type(k) is str and _is_utf8(k) for k in value):
            return {k: self.encode(v) for k, v in value.items()}
        return self.host.keep(value)

    def field(self, value: Any) -> Any:
        """A field of a message: text stays text, and everything else crosses as a state value does."""
        return value if isinstance(value, str) else self.encode(value)

    def dump(self, message: BaseMessage) -> dict[str, Any]:
        if isinstance(message, BaseMessageChunk):
            message = message_chunk_to_message(message)
        return {**{k: self.field(v) for k, v in dict(message).items()}, "type": message.type}

    def load(self, raw: dict[str, Any]) -> BaseMessage:
        return load_message(self.decode(raw))

    def encode_messages(self, value: Any) -> Any:
        """Whatever `add_messages` takes. Blood reads these and answers with messages, so they need not come back."""
        if isinstance(value, BaseMessage):
            return self.dump(value)
        if isinstance(value, dict):
            nested = {"__overwrite__", "kwargs"} | ({"value"} if value.get("type") == "__overwrite__" else set())
            return {str(k): self.encode_messages(v) if k in nested else self.field(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.encode_messages(v) for v in value]
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        return self.host.keep(value)

    def write(self, key: str, value: Any) -> Any:
        """One key of an update. An `Overwrite` crosses with its value beside it, for the channels that open it."""
        if key == SUMMARIZATION_EVENT and isinstance(value, dict) and isinstance(value.get("summary_message"), BaseMessage):
            # Blood reads the message inside the event, so it crosses as a message does.
            return {**self.encode({k: v for k, v in value.items() if k != "summary_message"}), "summary_message": self.dump(value["summary_message"])}
        encode = self.encode_messages if key in self.message_keys else self.encode
        if isinstance(value, Overwrite):
            return {**self.host.keep(value), "overwrite": encode(value.value)}
        return encode(value)

    def decode(self, value: Any) -> Any:
        if isinstance(value, dict):
            if "__host__" in value:
                return self.host.kept(value)
            return {k: self.decode(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.decode(v) for v in value]
        return value

    def interrupts(self, raw: list[dict[str, Any]]) -> tuple[Interrupt, ...]:
        return tuple(Interrupt(value=self.decode(i["value"]), id=i["id"]) for i in raw)

    def interrupt_values(self, interrupts: Any) -> list[dict[str, Any]]:
        return [{"value": self.encode(i.value), "id": i.id} for i in interrupts]

    def messages(self, raw: list[dict[str, Any]] | dict[str, Any] | None, copies: _Copies | None = None) -> list[BaseMessage]:
        """A conversation as Blood sent it. Kept messages come from `copies`, so the caller must be done with those."""
        if not isinstance(raw, dict):
            return [self.load(m) for m in raw or []]
        if isinstance(copies, _stream._Shared):  # noqa: SLF001
            return [m for part in raw["__kept__"] for m in ([self.load(part)] if isinstance(part, dict) else copies.read(*part))]
        copies = copies or _Copies()
        out: list[BaseMessage] = []
        used: set[int] = set()
        for part in raw["__kept__"]:
            if isinstance(part, dict):
                out.append(self.load(part))
                continue
            first, count = part
            end = first + count
            self.memory.grow(self.host.messages, end, self.load)
            self.memory.fill(copies, end)
            numbers = range(first, end)
            if used.isdisjoint(numbers) and self.memory.unchanged(copies, first, end):
                out += copies.messages[first:end]
            else:
                # A message that is there twice is two objects, so the second one is not from `copies`.
                out += [self.recall(number, None if number in used else copies) for number in numbers]
            if len(raw["__kept__"]) > 1:
                used.update(numbers)
        return out

    def recall(self, number: int, copies: _Copies | None) -> BaseMessage:
        """A kept message: the one in `copies` if nobody has changed it, or a new one."""
        kept = self.memory.kept[number]
        if kept is None:
            return self.load(self.host.messages[number])
        if copies is None:
            return kept.copy()
        if not kept.equals(copies.messages[number]):
            copies.put(number, kept.copy())
        return copies.messages[number]

    def refer(self, messages: list[Any], copies: _Copies) -> dict[str, Any]:
        """A conversation for Blood: `[first, count]` for messages it keeps, and the others in full."""
        if (run := self.memory.run(messages, copies)) is not None:
            return {"__kept__": [run]}
        parts: list[Any] = []
        for message in messages:
            number = self.memory.number(message)
            if number is None:
                parts.append(self.dump(message))
            elif parts and isinstance(parts[-1], list) and sum(parts[-1]) == number:
                parts[-1][1] += 1
            else:
                parts.append([number, 1])
        return {"__kept__": parts}

    def state(self, raw: dict[str, Any], copies: _Copies | None = None) -> dict[str, Any]:
        state = {k: self.channel_messages(v, copies) if k in self.message_keys else self.decode(v) for k, v in raw.items()}
        event = state.get(SUMMARIZATION_EVENT)
        if isinstance(event, dict) and isinstance(event.get("summary_message"), dict):
            state[SUMMARIZATION_EVENT] = {**event, "summary_message": load_message(event["summary_message"])}
        return state

    def channel_messages(self, raw: Any, copies: _Copies | None = None) -> Any:
        """The value of a channel of messages: the whole list, or what a command still has to write to one."""
        if isinstance(raw, list):
            return [self.channel_messages(v) for v in raw]
        if isinstance(raw, dict) and "__kept__" in raw:
            return self.messages(raw, copies)
        if isinstance(raw, dict) and "type" in raw:
            return self.load(raw)
        return self.decode(raw)

    def update(self, value: Any) -> Any:
        """What a node returned: the keys it writes, or the text of what is no update, which Blood refuses."""
        if value is None:
            return None
        if not isinstance(value, dict):
            if not (keys := get_cached_annotated_keys(type(value))):
                return str(value)
            value = dict(get_update_as_tuples(value, keys))
        return {str(k): self.write(k, v) for k, v in value.items()}

    # Specs

    def load_tool(self, spec: dict[str, Any]) -> Any:
        """The object a tool stands for. One that Blood runs has none, so middleware and models see its definition."""
        if spec["tag"] is not None:
            return self.decode(spec["tag"])
        if spec["name"] not in self.own_tools:
            function = json.loads(spec["definition"])["function"]
            tool = StructuredTool(name=spec["name"], description=spec["description"], args_schema=function["parameters"])
            self.own_tools[spec["name"]] = tool
            self.specs[self.host.keep(tool)["__host__"]] = spec
        return self.own_tools[spec["name"]]

    def model_facts(self, model: Any) -> dict[str, Any] | None:
        """What Blood needs to know about a host model: provider, profile and endpoint facts."""
        if model is None:
            return None
        anthropic = _loaded("langchain_anthropic.chat_models", "ChatAnthropic")
        bedrock = tuple(
            cls
            for cls in (
                _loaded("langchain_aws.chat_models.bedrock", "ChatBedrock"),
                _loaded("langchain_aws.chat_models.bedrock_converse", "ChatBedrockConverse"),
            )
            if cls is not None
        )
        fireworks = _loaded("langchain_fireworks.chat_models", "ChatFireworks")
        openai_base = _loaded("langchain_openai.chat_models.base", "BaseChatOpenAI")
        openai_chat = _loaded("langchain_openai.chat_models.base", "ChatOpenAI")
        openai_azure = _loaded("langchain_openai.chat_models.azure", "AzureChatOpenAI")
        file_models = tuple(cls for cls in (openai_chat, openai_azure) if cls is not None)
        kwargs = _attribute(model, "model_kwargs", {})
        if not isinstance(kwargs, dict):
            kwargs = {}
        profile = _attribute(model, "profile", None)
        if not isinstance(profile, dict):
            profile = {}
        extra_body = kwargs.get("extra_body", _attribute(model, "extra_body", None))
        if not isinstance(extra_body, dict):
            extra_body = None
        urls = []
        for attribute in ("root_client", "root_async_client"):
            client = _attribute(model, attribute, None)
            if client is not None:
                try:
                    urls.append(str(client.base_url))
                except Exception:  # noqa: BLE001
                    pass
        responses = _attribute(model, "use_responses_api", None)
        return {
            "is_anthropic": bool(anthropic is not None and isinstance(model, anthropic)),
            "is_bedrock": bool(bedrock and isinstance(model, bedrock)),
            "is_fireworks": bool(fireworks is not None and isinstance(model, fireworks)),
            "is_openai": bool(openai_base is not None and isinstance(model, openai_base)),
            "is_chat_openai": bool(openai_chat is not None and isinstance(model, openai_chat)),
            "openai_file_model": bool(file_models and isinstance(model, file_models)),
            "use_responses_api": responses if isinstance(responses, bool) else None,
            "use_responses_bool": bool(responses),
            "profile": self.encode(profile),
            "ls_provider": value if isinstance(value := _ls_params(model).get("ls_provider"), str) else None,
            "llm_type": value if isinstance(value := _attribute(model, "_llm_type", ""), str) else "",
            "attributes": {
                key: value
                for key in ("max_tokens", "max_completion_tokens", "max_output_tokens", "thinking")
                if isinstance(value := _attribute(model, key, None), (bool, int, dict))
            },
            "model_name": value if isinstance(value := _attribute(model, "model_name", None), str) else None,
            "model_kwargs_has_model": "model" in kwargs,
            "model_kwargs_model": value if isinstance(value := kwargs.get("model"), str) else None,
            "model_kwargs_has_prompt_cache_key": "prompt_cache_key" in kwargs,
            "model_kwargs_has_extra_body": "extra_body" in kwargs,
            "model_kwargs_extra_body": self.encode(kwargs.get("extra_body")) if isinstance(kwargs.get("extra_body"), dict) else None,
            "extra_body": self.encode(_attribute(model, "extra_body", None)) if isinstance(_attribute(model, "extra_body", None), dict) else None,
            "root_urls": urls,
            "base_model_id": value if isinstance(value := _attribute(model, "base_model_id", None), str) else None,
            "model_id": value if isinstance(value := _attribute(model, "model_id", None), str) else None,
            "model": value if isinstance(value := _attribute(model, "model", None), str) else None,
        }

    def schema(self, spec: Any) -> dict[str, Any]:
        """One schema of a structured output, with the tool LangChain makes of it."""
        return {
            "name": spec.name,
            "class_name": getattr(spec.schema, "__name__", "response_format"),
            "schema": spec.json_schema,
            "strict": spec.strict,
            "tool": self.tool(OutputToolBinding.from_schema_spec(spec).tool),
            "tag": None if spec.schema_kind == "json_schema" else self.host.keep(spec),
        }

    def response_format(self, value: Any) -> dict[str, Any] | None:
        """A `response_format` as `structured_output.blood` reads it."""
        if value is None:
            return None
        if id(value) in self.formats:
            return self.formats[id(value)][1]
        strategy = value if isinstance(value, (AutoStrategy, ToolStrategy, ProviderStrategy)) else AutoStrategy(schema=value)
        described: dict[str, Any] = {"tag": self.host.keep(value)}
        if isinstance(strategy, ProviderStrategy):
            described |= {"kind": "provider", "schemas": [self.schema(strategy.schema_spec)]}
        elif isinstance(strategy, ToolStrategy):
            handle = strategy.handle_errors
            described |= {
                "kind": "tool",
                "schemas": [self.schema(spec) for spec in strategy.schema_specs],
                "tool_message_content": strategy.tool_message_content,
                "handle_errors": handle if isinstance(handle, (bool, str)) else {"host": self.host.keep(handle)},
            }
        else:
            whole = None
            with contextlib.suppress(ValueError):
                whole = self.schema(ProviderStrategy(schema=strategy.schema).schema_spec)
            described |= {
                "kind": "auto",
                "schemas": [self.schema(spec) for spec in ToolStrategy(schema=strategy.schema).schema_specs],
                "provider_schema": whole,
            }
        self.formats[id(value)] = (value, described)
        return described

    def request_value(self, request: Any, copies: _Copies | None = None) -> dict[str, Any]:
        return {
            "response_format": self.response_format(request.response_format),
            "model": self.encode(request.model),
            "model_facts": self.model_facts(request.model),
            "system": self.dump(request.system_message) if request.system_message is not None else None,
            "messages": [self.dump(m) for m in request.messages] if copies is None else self.refer(request.messages, copies),
            "tools": [self.tool(t) for t in request.tools],
            "tool_choice": self.encode(request.tool_choice),
            "settings": self.encode(request.model_settings) if request.model_settings else None,
        }

    def _tool_from_spec(self, raw: dict[str, Any]) -> Any:
        """The host tool a Blood ToolSpec names, with any extras Blood changed."""
        if raw.get("tag") is None:
            return self.load_tool(raw)
        tool = self.decode(raw["tag"])
        extras = raw.get("extras")
        if isinstance(tool, BaseTool) and extras is not None:
            decoded = self.decode(extras)
            if decoded != (tool.extras or {}):
                tool = tool.model_copy(update={"extras": decoded})
        return tool

    def tools_from_specs(self, raw: list[dict[str, Any]] | None) -> list[Any]:
        return [self._tool_from_spec(t) for t in raw or []]

    def tool(self, tool: Any) -> dict[str, Any]:
        if isinstance(tool, dict):
            return {"name": str(tool.get("name") or tool.get("type") or ""), "hosted": True, "tag": self.host.keep(tool)}
        if not isinstance(tool, BaseTool):
            tool = as_tool(tool)
        tag = self.host.keep(tool)
        if tag["__host__"] not in self.specs:
            try:
                converted = convert_to_openai_tool(tool)
                definition = json.dumps(converted, ensure_ascii=False, separators=(",", ":")) if isinstance(converted, dict) else ""
            except Exception:  # noqa: BLE001  # A tool no converter accepts keeps the empty schema Blood falls back to.
                definition = ""
            self.specs[tag["__host__"]] = {
                "name": tool.name,
                "description": tool.description or "",
                "definition": definition,
                "return_direct": bool(getattr(tool, "return_direct", False)),
                "params": _hidden_params(tool),
                "extras": self.field(getattr(tool, "extras", None)),
                "tag": tag,
            }
        return self.specs[tag["__host__"]]

    def channels(self, schema: type) -> list[dict[str, Any]]:
        out = []
        for key, hint in typing.get_type_hints(schema, include_extras=True).items():
            private = _is_private(hint)
            while typing.get_origin(hint) in (typing.Required, typing.NotRequired):
                hint = typing.get_args(hint)[0]
            channel: dict[str, Any] = {"key": key, "kind": "last", "private": private}
            for meta in getattr(hint, "__metadata__", ()):
                if isinstance(meta, OmitFromSchema):
                    channel["input"] = channel.get("input", True) and not meta.input
                    channel["output"] = channel.get("output", True) and not meta.output
            self._channel_type(channel, _get_channel(key, hint))
            if channel["kind"] in ("messages", "messages_delta"):
                self.message_keys.add(key)
            out.append(channel)
        return out

    def _channel_type(self, channel: dict[str, Any], built: Any) -> None:
        """Declare what LangGraph itself reads from the annotation: the channel, its reducer and its empty value."""
        if isinstance(built, DeltaChannel):
            if built.reducer is _messages_delta_reducer:
                channel["kind"] = "messages_delta"
                return
            channel["kind"] = "delta"
            channel["tag"] = self.host.keep(built.reducer)
            try:
                channel["initial"] = self.encode(built.from_checkpoint(MISSING).get())
            except Exception:  # noqa: BLE001
                pass
        elif isinstance(built, BinaryOperatorAggregate):
            if built.operator is add_messages:
                channel["kind"] = "messages"
                return
            channel["kind"] = "fold"
            channel["tag"] = self.host.keep(built.operator)
            if built.is_available():
                channel["initial"] = self.encode(built.get())
        elif isinstance(built, EphemeralValue):
            channel["kind"] = "ephemeral"
            channel["guard"] = built.guard
        elif isinstance(built, UntrackedValue):
            channel["kind"] = "untracked"
            channel["guard"] = built.guard
        elif isinstance(built, AnyValue):
            channel["kind"] = "ephemeral"
            channel["guard"] = False

    def middleware(self, middleware: AgentMiddleware) -> dict[str, Any]:
        hooks = [h for h in HOOKS if _overrides(middleware, h) or _overrides(middleware, _async_name(h))]
        jumps = [h for h in JUMPING_HOOKS if h in hooks and _jump_targets(middleware, h)]
        return {
            "name": middleware.name,
            "hooks": hooks,
            "jumps": jumps,
            "targets": {h: _jump_targets(middleware, h) for h in jumps},
            "async_only": {
                h: getattr(getattr(middleware, _async_name(h)), "__name__", None)
                for h in JUMPING_HOOKS
                if h in hooks and not _overrides(middleware, h)
            },
            "tools": [self.tool(t) for t in getattr(middleware, "tools", None) or []],
            "channels": self.channels(middleware.state_schema),
            "tag": self.host.keep(middleware),
        }


def _jump_targets(middleware: AgentMiddleware, hook: str) -> list[str]:
    for method in (hook, _async_name(hook)):
        if _overrides(middleware, method) and (targets := getattr(getattr(type(middleware), method), "__can_jump_to__", None)):
            return list(targets)
    return []


def _is_private(hint: Any) -> bool:
    origin = typing.get_origin(hint)
    if origin is Annotated:
        return any(meta is PrivateStateAttr for meta in typing.get_args(hint)[1:])
    return origin is not None and any(_is_private(arg) for arg in typing.get_args(hint))


def _markers(hint: Any) -> list[Any]:
    """A hint and what an `Annotated` or a union in it is made of."""
    found = [hint]
    if typing.get_origin(hint) in (typing.Annotated, typing.Union, types.UnionType):
        for part in typing.get_args(hint):
            found += _markers(part)
    return found


def _marks(marker: Any, cls: type) -> bool:
    kind = typing.get_origin(marker) or marker
    return isinstance(marker, cls) or (inspect.isclass(kind) and issubclass(kind, cls))


def _hidden_params(tool: BaseTool) -> list[dict[str, Any]]:
    """The parameters the tool's author hid from the model, and what each asks for."""
    function = getattr(tool, "func", None) or getattr(tool, "coroutine", None)
    schema = tool.get_input_schema()
    hints = typing.get_type_hints(function, include_extras=True) if function else {}
    out = []
    for name, hint in {**hints, **get_all_basemodel_annotations(schema)}.items():
        markers = _markers(hint)
        state = [m for m in markers if _marks(m, InjectedState)]
        param = {
            "name": name,
            "state": bool(state),
            "field": next((m.field for m in state if isinstance(m, InjectedState) and m.field), None),
            "optional": name in schema.model_fields and not schema.model_fields[name].is_required(),
            "store": any(_marks(m, InjectedStore) for m in markers),
            "runtime": name == "runtime" or any(_marks(m, ToolRuntime) for m in markers),
            "stripped": any(_marks(m, InjectedToolArg) for m in markers),
        }
        if param["state"] or param["store"] or param["runtime"] or param["stripped"]:
            out.append(param)
    return out


def _ls_params(model: Any) -> dict[str, Any]:
    params = model._get_ls_params() if hasattr(model, "_get_ls_params") else {}  # noqa: SLF001
    return params if isinstance(params, dict) else {}


def model_facts(model: Any) -> dict[str, Any] | None:
    """The facts Blood reads about a host model, without importing its provider package."""
    return Wire(_blood.Host()).model_facts(model)


def _summary_config() -> dict[str, Any]:
    from deepagents.middleware.summarization import _SUMMARY_CONFIG

    return _SUMMARY_CONFIG


# A run uses about one set per wrapper it is inside of, and one more per stateful tool of a turn.
SPARE_SETS = 8


def _names(given: Any) -> Any:
    """The nodes `interrupt_before` or `interrupt_after` names: a string as it is, else a list."""
    return given if given is None or isinstance(given, str) else list(given)


def _gathered(chunks: list[Any], stream_mode: Any, version: str) -> Any:
    """What `invoke` returns of a stream, as LangGraph makes it."""
    if stream_mode != "values":
        return chunks
    if version == "v2":
        values = [c for c in chunks if c["type"] == "values"]
        return GraphOutput(value=values[-1]["data"] if values else None, interrupts=tuple(i for c in values for i in c["interrupts"]))
    latest, interrupts = None, []
    for *_ns, mode, payload in chunks:
        if mode == "updates" and isinstance(payload, dict) and payload.get("__interrupt__") is not None:
            interrupts.extend(payload["__interrupt__"])
        elif mode == "values":
            latest = payload
    if interrupts:
        return {**(latest if isinstance(latest, dict) else {}), "__interrupt__": interrupts}
    return latest


class Session:
    """What the operations Blood calls back into share during one run."""

    def __init__(self, agent: Agent, config: dict[str, Any] | None, context: Any, *, is_async: bool) -> None:
        self.agent = agent
        self.wire = agent.wire.fork()
        self.config = ensure_config(agent.config, config)
        self.config["metadata"] = dict(self.config["metadata"])
        schema = agent.context_schema
        if isinstance(context, dict) and schema is not None and (is_dataclass(schema) or issubclass(schema, BaseModel)):
            context = schema(**context)
        self.context = context
        self.is_async = is_async
        self.spare: list[_Copies] = []
        self.turn = threading.Lock()
        self.configurable = self.config.get("configurable") or {}
        parent = self.configurable.get(CONFIG_KEY_RUNTIME)
        if agent.store is None and parent is not None and parent.store is not None:
            self.agent = copy.copy(agent)
            self.agent.store = parent.store
            self.agent.agent = {**agent.agent, "has_store": True}
        own = agent.checkpointer
        self.saver = self.configurable.get(CONFIG_KEY_CHECKPOINTER) if own is None or own is True else own or None
        self.pads: dict[str, PregelScratchpad] = {}
        self.loose: dict[tuple[str, int], list[Any]] = {}
        self.loaded: dict[str, Any] = {}
        self.plan: dict[str, Any] = {"modes": [], "shares": False}
        self.graph_run: Any = None
        self.node_runs: dict[str, Any] = {}
        self.listener: _stream.Listener | None = None
        self.outer = self.configurable.get(CONFIG_KEY_STREAM)
        self.events: _stream.Events | None = None
        self.follows = False
        self.answer: Any = None
        self.returned: Any = None

    # What the run tells while it goes on

    def manager(self, config: dict[str, Any]) -> Any:
        return (get_async_callback_manager_for_config if self.is_async else get_callback_manager_for_config)(config)

    def begin(self, graph_input: Any, output_keys: Any = None) -> Any:
        """Set up callbacks and events the way LangGraph's `stream` does. In an async run the result is awaitable."""
        manager = self.manager(self.config)
        if CONFIG_KEY_TASK_ID not in self.configurable:
            for handlers in (manager.handlers, manager.inheritable_handlers):
                handlers[:] = [h for h in handlers if not isinstance(h, (StreamMessagesHandler, _stream.Listener)) or h.subgraphs]
        self.follows = bool(manager.handlers)
        if self.plan["modes"] or self.outer is not None:
            self.events = _stream.Events(self.wire, self.saver_config, self.loaded, self.outer, output_keys if isinstance(output_keys, str) else None)
            self.wire.host.listener = self.events
        name = self.config.get("run_name") or self.agent.get_name()
        started = manager.on_chain_start(None, graph_input, name=name, run_id=self.config.get("run_id"))
        return self._then(started, self.began) if self.is_async else self.began(started)

    def began(self, graph_run: Any) -> None:
        self.graph_run = graph_run
        if "messages" in self.plan["modes"]:
            self.listener = _stream.Listener(self.wire.host.tell, self.wire.encode, self.events.told, subgraphs=self.plan["shares"])
            graph_run.inheritable_handlers.append(self.listener)

    def stream_params(self, output_keys: Any = None, *, every_key: bool = False, paced: bool = False) -> dict[str, Any]:
        return {
            "modes": self.plan["modes"],
            "outer": sorted(self.outer.modes) if self.outer is not None else [],
            "subgraphs": self.plan["shares"],
            "output_keys": list(output_keys) if isinstance(output_keys, tuple) else output_keys,
            "every_key": every_key,
            "paced": paced,
        }

    def writer(self) -> Callable[[Any], None]:
        """Where `get_stream_writer` writes to."""
        if "custom" in self.plan["modes"]:

            def write(value: Any) -> None:
                ns = self.run_config()["configurable"][CONFIG_KEY_CHECKPOINT_NS]
                self.wire.host.tell({"on": "custom", "ns": ns, "data": self.events.told.keep(value)})

            return write
        if self.outer is not None and CONFIG_KEY_RUNTIME in self.configurable:
            return self.configurable[CONFIG_KEY_RUNTIME].stream_writer
        return lambda _value: None

    def node_start(self, params: dict[str, Any], _next: Callable[..., Any]) -> Any:
        task = params["task"]
        run_id = uuid.uuid4()
        if self.listener is not None:
            self.listener.own.add(run_id)
        given = params["input"]
        given = self.wire.state(given) if isinstance(given, dict) else self.wire.decode(given)
        config = {**self.task_config(task), "callbacks": self.graph_run.get_child(f"graph:step:{task['step']}")}
        started = self.manager(config).on_chain_start(None, given, name=params["name"], run_id=run_id)

        def keep(run: Any) -> None:
            self.node_runs[task["id"]] = run

        return self._then(started, keep) if self.is_async else keep(started)

    def node_end(self, params: dict[str, Any], _next: Callable[..., Any]) -> Any:
        run = self.node_runs.pop(params["task"]["id"], None)
        if run is None:
            return None
        if "error" in params:
            pending = run.on_chain_error(_blood.exception(params["error"], self.wire.host))
        else:
            writes = [self.wire.state(w) for w in params["writes"]]
            output = self.node_output(params["name"], writes, commands=params["commands"])
            taps = [h for h in run.handlers if isinstance(h, _StreamingCallbackHandler)]
            if self.is_async:
                return self._ended(run, output, taps)
            for tap in taps:
                collections.deque(tap.tap_output_iter(run.run_id, iter([output])), maxlen=0)
            pending = run.on_chain_end(output)
        return self._then(pending, lambda _value: None) if self.is_async else None

    @staticmethod
    async def _ended(run: Any, output: Any, taps: list[Any]) -> None:
        """End a node whose output is a stream of one piece, for who listens to it as `astream_events` does."""

        async def pieces() -> AsyncIterator[Any]:
            yield output

        for tap in taps:
            async for _ in tap.tap_output_aiter(run.run_id, pieces()):
                pass
        await run.on_chain_end(output)

    @staticmethod
    def node_output(name: str, writes: list[dict[str, Any]], *, commands: bool) -> Any:
        """What the node's function returns upstream: commands from the model, messages from a tool, an update from a hook."""
        if commands:
            return [Command(update=w) for w in writes]
        if name == "tools":
            return {"messages": [m for w in writes for m in w["messages"]]}
        return writes[0] if writes else None

    def pass_on(self, event: tuple[tuple[str, ...], str, Any]) -> None:
        """An event of a graph inside this run. Through Blood, which keeps it in order with the tokens around it."""
        ns, mode, data = event
        self.wire.host.tell({"on": "graph", "ns": "|".join(ns), "mode": mode, "data": self.events.told.keep(data)})

    def thread(self) -> dict[str, Any]:
        """What the config says of the thread, and of the task this run is part of."""
        nested = CONFIG_KEY_TASK_ID in self.configurable
        thread_id = self.configurable.get(CONFIG_KEY_THREAD_ID)
        return {
            "checkpointer": self.saver is not None,
            "sqlite": getattr(self.saver, "blood_sqlite", None),
            "configurable": bool(self.configurable),
            "thread_id": None if thread_id is None else str(thread_id),
            "checkpoint_id": self.configurable.get(CONFIG_KEY_CHECKPOINT_ID),
            "nested": nested,
            "ns": self.configurable.get(CONFIG_KEY_CHECKPOINT_NS),
            "nth": self.configurable[CONFIG_KEY_SCRATCHPAD].subgraph_counter() if nested and self.saver is not None else 0,
            "resuming": bool(self.configurable.get(CONFIG_KEY_RESUMING)),
            "answers": self.wire.encode(self.configurable.get(CONFIG_KEY_RESUME_MAP)),
            "loose": self.wire.encode(self._loose_answer(nested)),
        }

    def _loose_answer(self, nested: bool) -> Any:
        """LangGraph's answer for a task that named no question, given to the first one that asks."""
        pad = self.configurable.get(CONFIG_KEY_SCRATCHPAD)
        if not nested or pad is None or not self.configurable.get(CONFIG_KEY_RESUMING):
            return None
        return pad.get_null_resume(True)

    def scratchpad(self, task: dict[str, Any]) -> PregelScratchpad:
        """What `interrupt()` and a graph inside the task count with. One per task, whichever of its callbacks asks."""
        if task["id"] not in self.pads:
            # An answer that names no question goes to the first task of the step that asks, so they share it.
            loose = [self.wire.decode(v) for v in task["loose"]]
            if loose:
                loose = self.loose.setdefault((task["checkpoint_id"], task["step"]), loose)

            def null_resume(consume: bool = False) -> Any:  # noqa: FBT001, FBT002
                try:
                    return loose.pop() if consume else loose[0]
                except IndexError:
                    return None
            self.pads[task["id"]] = PregelScratchpad(
                step=task["step"],
                stop=task["step"] + 1,
                call_counter=itertools.count().__next__,
                interrupt_counter=itertools.count().__next__,
                get_null_resume=null_resume,
                resume=[self.wire.decode(v) for v in task["resume"]],
                subgraph_counter=itertools.count().__next__,
            )
        return self.pads[task["id"]]

    def _nested_ns(self, ns: str) -> str:
        """A task's namespace under that of the task this run is part of, as LangGraph names it."""
        outer = self.configurable.get(CONFIG_KEY_CHECKPOINT_NS) if CONFIG_KEY_TASK_ID in self.configurable else None
        return f"{outer}|{ns}" if outer and not ns.startswith(f"{outer}|") else ns

    def task_config(self, task: dict[str, Any]) -> dict[str, Any]:
        """The config LangGraph gives a task."""
        keys = {
            CONFIG_KEY_TASK_ID: task["id"],
            CONFIG_KEY_CHECKPOINT_NS: self._nested_ns(task["ns"]),
            CONFIG_KEY_CHECKPOINT_ID: None,
            CONFIG_KEY_SCRATCHPAD: self.scratchpad(task),
            CONFIG_KEY_SEND: lambda _writes: None,
            CONFIG_KEY_RUNTIME: self.runtime(),
            CONFIG_KEY_RESUMING: task["resuming"],
        }
        if task["answers"]:
            keys[CONFIG_KEY_RESUME_MAP] = self.wire.decode(task["answers"])
        if self.saver is not None:
            keys[CONFIG_KEY_CHECKPOINTER] = self.saver
        if self.plan["shares"]:
            keys[CONFIG_KEY_STREAM] = StreamProtocol(self.pass_on, {*self.plan["modes"], *(self.outer.modes if self.outer is not None else ())})
        metadata = {k: tuple(v) if isinstance(v, list) else v for k, v in task["metadata"].items()}
        run = self.node_runs.get(task["id"])
        return {
            **{k: v for k, v in self.config.items() if k not in ("run_name", "run_id")},
            "configurable": {**self.configurable, **keys},
            "metadata": {**self.config["metadata"], **metadata},
            "callbacks": self.graph_run.get_child() if run is None else run.get_child("seq:step:1"),
        }

    def in_task(self, operation: Callable[..., Any]) -> Callable[..., Any]:
        """Run a callback under its task's config, and tell Blood what was answered before a question."""

        def asked(error: GraphInterrupt, task: dict[str, Any]) -> None:
            resume = self.scratchpad(task).resume
            error.blood_cause = {"interrupts": self.wire.interrupt_values(error.args[0]), "resume": [self.wire.encode(v) for v in resume]}

        async def awaited(pending: Any, task: dict[str, Any]) -> Any:
            token = var_child_runnable_config.set(self.task_config(task))
            try:
                return await pending
            except GraphInterrupt as error:
                asked(error, task)
                raise
            except asyncio.CancelledError as error:
                if asyncio.current_task().cancelling():
                    raise
                raise NodeCancelledError(task["metadata"]["langgraph_node"]) from error
            finally:
                var_child_runnable_config.reset(token)

        def run(params: dict[str, Any], next_: Callable[..., Any]) -> Any:
            task = params["task"]
            if task is None:
                return operation(params, next_)
            token = var_child_runnable_config.set(self.task_config(task))
            try:
                result = operation(params, next_)
            except GraphInterrupt as error:
                asked(error, task)
                raise
            except asyncio.CancelledError as error:
                raise NodeCancelledError(task["metadata"]["langgraph_node"]) from error
            finally:
                var_child_runnable_config.reset(token)
            return awaited(result, task) if inspect.isawaitable(result) else result

        return run

    def run_config(self) -> dict[str, Any]:
        return var_child_runnable_config.get() or self.config

    # The checkpointer

    def saver_config(self, ns: str, checkpoint_id: str | None) -> dict[str, Any]:
        configurable = {**self.configurable, CONFIG_KEY_THREAD_ID: str(self.configurable[CONFIG_KEY_THREAD_ID]), CONFIG_KEY_CHECKPOINT_NS: ns}
        configurable.pop(CONFIG_KEY_CHECKPOINT_ID, None)
        if checkpoint_id is not None:
            configurable[CONFIG_KEY_CHECKPOINT_ID] = checkpoint_id
        return {"configurable": configurable, "metadata": self.config["metadata"]}

    def checkpoint_list(self, params: dict[str, Any], _next: Callable[..., Any]) -> Any:
        config = self.saver_config(params["ns"], params["checkpoint_id"])
        before = None if params["before"] is None else self.saver_config(params["ns"], params["before"])
        options = {"filter": self.wire.decode(params["filter"]), "before": before, "limit": params["limit"]}
        if self.is_async:

            async def listed() -> list[Any]:
                found = [saved async for saved in self.saver.alist(config, **options)]
                return [await self.asaved_value(saved) for saved in found]

            return listed()
        # All of them first: SQLite's checkpointer is locked while its list is read.
        return [self.saved_value(saved) for saved in list(self.saver.list(config, **options))]

    def checkpoint_load(self, params: dict[str, Any], _next: Callable[..., Any]) -> Any:
        config = self.saver_config(params["ns"], params["checkpoint_id"])
        if self.is_async:

            async def loaded() -> Any:
                return await self.asaved_value(await self.saver.aget_tuple(config))

            return loaded()
        return self.saved_value(self.saver.get_tuple(config))

    def unstored(self, saved: Any) -> list[str]:
        """The channels LangGraph stored as writes only at this checkpoint."""
        if saved is None:
            return []
        checkpoint = saved.checkpoint
        folded = [c["key"] for c in self.agent.agent["channels"] if c["kind"] in ("messages", "messages_delta", "fold", "delta")]
        return [k for k in folded if k in checkpoint["channel_versions"] and k not in checkpoint["channel_values"]]

    def saved_value(self, saved: Any) -> dict[str, Any] | None:
        missing = self.unstored(saved)
        return self.checkpoint_value(saved, self.saver.get_delta_channel_history(config=saved.config, channels=missing) if missing else {})

    async def asaved_value(self, saved: Any) -> dict[str, Any] | None:
        missing = self.unstored(saved)
        return self.checkpoint_value(saved, await self.saver.aget_delta_channel_history(config=saved.config, channels=missing) if missing else {})

    def stored(self, channel: str, value: Any) -> Any:
        if channel == TASKS:
            return [send.node for send in value if isinstance(send, Send)]
        if channel == START:
            return self.wire.update(value)
        return self.wire.write(channel, value.value if isinstance(value, _DeltaSnapshot) else value)

    def checkpoint_value(self, saved: Any, history: Any) -> dict[str, Any] | None:
        if saved is None:
            return None
        checkpoint = saved.checkpoint
        self.loaded[checkpoint["id"]] = saved.metadata
        return {
            "checkpoint": {
                "id": checkpoint["id"],
                "ts": checkpoint["ts"],
                "channel_values": {k: self.stored(k, v) for k, v in checkpoint["channel_values"].items()},
                "channel_versions": checkpoint["channel_versions"],
                "versions_seen": checkpoint["versions_seen"],
            },
            "parent": saved.parent_config["configurable"][CONFIG_KEY_CHECKPOINT_ID] if saved.parent_config else None,
            "metadata": {key: saved.metadata.get(key) for key in ("source", "step")},
            "writes": [{"task": task, "channel": c, "value": self.saved_write(c, v)} for task, c, v in saved.pending_writes or []],
            "replays": [
                {"key": k, "writes": [self.wire.write(k, v) for _, _, v in h["writes"]], **({"seed": self.stored(k, h["seed"])} if "seed" in h else {})}
                for k, h in history.items()
            ],
        }

    def saved_write(self, channel: str, value: Any) -> Any:
        if channel == "__error__":
            return value if isinstance(value, str) else repr(value)
        if channel == TASKS:
            return None
        return self.wire.interrupt_values(value) if channel == "__interrupt__" else self.wire.write(channel, value)

    def next_version(self, checkpoint: dict[str, Any]) -> Any:
        """The saver's next version, from the highest stored one.

        A thread main wrote has text versions, `step.checkpoint id` zero-padded. A saver that counts in whole numbers
        refuses text, so its numbers are taken from before the dot instead.
        """
        versions = checkpoint["channel_versions"]
        try:
            return self.saver.get_next_version(max(versions.values(), default=None), None)
        except (NotImplementedError, TypeError) as error:
            numbers = {k: self._version_number(v) for k, v in versions.items()}
            if any(v is None for v in numbers.values()):
                raise error
            converted: dict[str, Any] = {k: v for k, v in numbers.items() if v is not None}
            checkpoint["channel_versions"] = converted
            seen = checkpoint.get("versions_seen")
            if isinstance(seen, dict):
                checkpoint["versions_seen"] = {
                    node: {channel: self._version_number(value) for channel, value in channels.items()}
                    for node, channels in seen.items()
                    if isinstance(channels, dict)
                }
            return self.saver.get_next_version(max(converted.values(), default=None), None)

    @staticmethod
    def _version_number(version: Any) -> Any:
        if isinstance(version, int):
            return version
        if isinstance(version, str):
            head = version.split(".", 1)[0]
            if head.isdigit():
                return int(head)
        return None

    def checkpoint_save(self, params: dict[str, Any], _next: Callable[..., Any], copies: _Copies) -> Any:
        config = self.saver_config(params["ns"], params["parent"])
        checkpoint = params["checkpoint"]
        checkpoint["channel_values"] = self.wire.state(checkpoint["channel_values"], copies)
        if START in checkpoint["channel_values"]:
            checkpoint["channel_values"][START] = self.wire.state(checkpoint["channel_values"][START])
        if params["calls"]:
            checkpoint["channel_values"][TASKS] = [self.send(call) for call in params["calls"]]
        version = self.next_version(checkpoint)
        changed = dict.fromkeys(params["changed"], version)
        checkpoint["channel_versions"] |= changed
        put = self.saver.aput if self.is_async else self.saver.put
        done = put(config, checkpoint, params["metadata"], changed)
        return self._then(done, lambda _config: version) if self.is_async else version

    def send(self, call: dict[str, Any]) -> Send:
        return Send("tools", [self.wire.decode(call)])

    def checkpoint_record(self, params: dict[str, Any], _next: Callable[..., Any]) -> Any:
        config = self.saver_config(params["ns"], params["checkpoint_id"])
        special = {"__interrupt__": self.wire.interrupts, TASKS: self.send}
        writes = [(c, special[c](v) if c in special else self.wire.state({c: v})[c]) for c, v in params["writes"]]
        put = self.saver.aput_writes if self.is_async else self.saver.put_writes
        path = (params["path"],) if "task_path" in inspect.signature(put).parameters else ()
        return put(config, writes, params["task"], *path)

    # `interrupt_on`

    def review(self, params: dict[str, Any]) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        call = {**self.wire.decode(params["call"]), "type": "tool_call"}
        return self.wire.decode(params["rule"]), call, self.wire.state(params["state"])

    def review_when(self, params: dict[str, Any], _next: Callable[..., Any]) -> bool:
        when, call, state = self.review(params)
        runtime = ToolRuntime(
            state=state,
            context=self.context,
            config=self.run_config(),
            stream_writer=self.writer(),
            tool_call_id=call.get("id"),
            store=self.agent.store,
        )
        return bool(when(ToolCallRequest(tool_call=call, tool=None, state=state, runtime=runtime)))

    def review_describe(self, params: dict[str, Any], _next: Callable[..., Any]) -> str:
        describe, call, state = self.review(params)
        return describe(call, state, self.runtime())

    def call_config(self, call: dict[str, Any]) -> dict[str, Any]:
        """The config of a tool call, which names the call in the metadata of what it runs, as `ToolNode` has it."""
        config = self.run_config()
        return {**config, "metadata": {**config["metadata"], "lc_tool_call_id": call.get("id")}}

    def runtime(self) -> Runtime:
        return Runtime(context=self.context, store=self.agent.store, stream_writer=self.writer())

    def tool_runtime(self, state: dict[str, Any], call_id: str | None) -> ToolRuntime:
        return ToolRuntime(
            state=state,
            context=self.context,
            config=self.call_config({"id": call_id}),
            stream_writer=self.writer(),
            tool_call_id=call_id,
            store=self.agent.store,
            tools=[self.wire.decode(t["tag"]) for t in self.agent.agent["node_tools"]],
        )

    def lent(self, operation: Callable[..., Any], count: int) -> Callable[..., Any]:
        """`operation` with `count` sets of messages nobody else uses until it is done. Most of a conversation is the
        same from one callback to the next, so the sets are used again instead of being built anew."""

        def run(params: dict[str, Any], next_: Callable[..., Any]) -> Any:
            with self.turn:
                sets = [self.spare.pop() if self.spare else _Copies() for _ in range(count)]
            result = operation(params, next_, *sets)
            if inspect.isawaitable(result):
                return self._then(result, lambda value: back(value, sets))
            return back(result, sets)

        def back(value: Any, sets: list[_Copies]) -> Any:
            with self.turn:
                self.spare += sets[::-1]
                del self.spare[:-SPARE_SETS]
            return value

        return run

    # Callbacks. Each takes Blood's params and `next`, and those that get messages the sets they come from.

    def model_invoke(self, params: dict[str, Any], _next: Callable[..., Any], copies: _Copies) -> Any:
        model, messages = self._bound(params, copies)
        # A middleware's own summary is not part of the conversation, so its call is tagged as upstream tags it.
        tagged = (_summary_config(),) if params.get("summary") else ()
        if self.is_async:
            return self._then(model.ainvoke(messages, *tagged), self.wire.dump)
        return self.wire.dump(model.invoke(messages, *tagged))

    def _bound(self, params: dict[str, Any], copies: _Copies) -> tuple[Any, list[BaseMessage]]:
        model = self.wire.decode(params["model"])
        messages = self.wire.messages(params["messages"], copies)
        if params.get("system"):
            messages = [self.wire.load(params["system"]), *messages]
        settings = self.wire.decode(params.get("settings") or {})
        tools = self.wire.tools_from_specs(params.get("tools"))
        if params.get("bind") == "tools":
            choice = {"tool_choice": self.wire.decode(params["tool_choice"])} if "tool_choice" in params else {}
            model = model.bind_tools(tools, **choice, **settings)
        elif params.get("bind") == "settings":
            model = model.bind(**settings)
        return model, messages

    def tool_invoke(self, params: dict[str, Any], _next: Callable[..., Any], copies: _Copies) -> Any:
        request = params["request"]
        tool = self.wire.decode(request["tool"]["tag"])
        # Few tools look at the state, and it holds the whole conversation.
        state = functools.cache(lambda: self.wire.state(params["state"], copies))
        call = self.wire.decode(request["call"])
        args = dict(call.get("args") or {})
        for param in params["fill"]:
            if param["state"]:
                args[param["name"]] = state() if param["field"] is None else state()[param["field"]]
            if param["store"]:
                args[param["name"]] = self.agent.store
            if param["runtime"]:
                args[param["name"]] = self.tool_runtime(state(), call.get("id"))
        call_args = {**call, "args": args, "type": "tool_call"}
        access = _StateAccess(state)
        if self.is_async:
            return self._guard(tool, call_args, access)
        try:
            with access.within(self.call_config(call_args)) as config:
                value = tool.invoke(call_args, config)
        except ValidationError as error:
            return self.invalid(error)
        return self.reply(self._with_sent(value, access))

    async def _guard(self, tool: Any, call_args: dict[str, Any], access: _StateAccess) -> Any:
        try:
            with access.within(self.call_config(call_args)) as config:
                value = await tool.ainvoke(call_args, config)
        except ValidationError as error:
            return self.invalid(error)
        return self.reply(self._with_sent(value, access))

    def _with_sent(self, value: Any, access: _StateAccess) -> Any:
        """A tool's result with what it wrote to the state besides. LangGraph applies those writes before the result's."""
        if not access.sent:
            return value
        if isinstance(value, BaseMessage):
            return Command(update={**access.sent, "messages": [value]})
        if isinstance(value, list):
            return [Command(update=access.sent), *value]
        if isinstance(value, Command) and isinstance(value.update, dict):
            update = dict(value.update)
            for channel, sent in access.sent.items():
                given = update.get(channel, {})
                update[channel] = {**sent, **given} if isinstance(given, dict) else given
            return replace(value, update=update)
        return value

    def invalid(self, error: ValidationError) -> dict[str, Any]:
        details = [{"loc": [str(part) for part in e["loc"]], "msg": e.get("msg", "Unknown error")} for e in error.errors()]
        return {"invalid": details}

    def reply(self, value: Any) -> dict[str, Any]:
        if isinstance(value, BaseMessage):
            return {"message": self.wire.dump(value)}
        if isinstance(value, Command):
            return {"command": self.command(value)}
        if isinstance(value, list) and all(isinstance(v, (BaseMessage, Command)) for v in value):
            return {"many": [self.reply(v) for v in value]}
        return {"unexpected": type(value).__name__}

    def command(self, command: Command) -> dict[str, Any]:
        update = command.update
        pairs = None
        if isinstance(update, (list, tuple)):
            pairs = repr(update)
            update = dict(update)
        return {
            "update": self.wire.update(update),
            "goto": self.wire.encode(command.goto) if command.goto else None,
            "resume": self.wire.encode(command.resume),
            "graph": command.graph,
            "pairs": pairs,
            "tag": self.wire.host.keep(command),
        }

    def hook(self, hook: str) -> Callable[..., Any]:
        def run(params: dict[str, Any], _next: Callable[..., Any], copies: _Copies) -> Any:
            middleware = self.wire.decode(params["middleware"])
            state = self.wire.state(params["state"], copies)
            use_async = self.is_async and _overrides(middleware, _async_name(hook))
            method = getattr(middleware, _async_name(hook) if use_async else hook)
            # LangGraph reads one signature for both, the sync one if there is one.
            declared = getattr(middleware, hook if _overrides(middleware, hook) else _async_name(hook))
            access = _StateAccess(lambda: state)
            if use_async:

                async def awaited() -> Any:
                    with access.within(self.run_config()):
                        result = await method(state, **self.arguments(declared))
                    return self.hook_value(self._with_written(result, access))

                return awaited()
            with access.within(self.run_config()):
                result = method(state, **self.arguments(declared))
            return self.hook_value(self._with_written(result, access))

        return run

    def _with_written(self, value: Any, access: _StateAccess) -> Any:
        """A hook's result after what it wrote to the state besides, as commands: LangGraph takes each as a write."""
        if not access.sent:
            return value
        written = Command(update=dict(access.sent))
        if value is None:
            return [written]
        returned = value if isinstance(value, (list, tuple)) else [value]
        if all(isinstance(v, Command) for v in returned):
            return [written, *returned]
        return [written, Command(update=value)]

    def hook_value(self, value: Any) -> Any:
        commands = value if isinstance(value, (list, tuple)) else [value]
        if commands and all(isinstance(c, Command) for c in commands):
            return [self.command(c) for c in commands]
        return self.wire.update(value)

    def arguments(self, function: Callable[..., Any]) -> dict[str, Any]:
        """What LangGraph passes a node besides the state, by the names and annotations it looks for."""
        runtime = self.runtime()
        values = {
            "config": self.run_config(),
            "runtime": runtime,
            "store": runtime.store,
            "writer": runtime.stream_writer,
            "previous": runtime.previous,
            "error": None,
        }
        parameters = inspect.signature(function).parameters
        return {
            name: values[name]
            for name, hints, _, _ in KWARGS_CONFIG_KEYS
            if name in parameters
            and parameters[name].kind in VALID_KINDS
            and (hints == (ANY_TYPE,) or parameters[name].annotation in hints)
        }

    def model_request(self, raw: dict[str, Any], state: dict[str, Any], copies: _Copies) -> ModelRequest:
        return ModelRequest(
            model=self.wire.decode(raw["model"]),
            messages=self.wire.messages(raw["messages"], copies),
            system_message=self.wire.load(raw["system"]) if raw.get("system") else None,
            tools=self.wire.tools_from_specs(raw.get("tools")),
            tool_choice=self.wire.decode(raw.get("tool_choice")),
            response_format=self.wire.decode(raw["response_format"]["tag"]) if raw.get("response_format") else None,
            model_settings=self.wire.decode(raw.get("settings") or {}),
            state=state,
            runtime=self.runtime(),
        )

    def replaced_state(self, request: Any, given: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
        """The state of a request a wrapper passed on, if it gave another or assigned to this one."""
        state = request.state
        if state is given and len(state) == len(before) and all(state.get(k, MISSING) is v for k, v in before.items()):
            return {}
        return {"state": {str(k): self.wire.write(k, v) for k, v in state.items()}}

    def model_request_value(self, request: ModelRequest, copies: _Copies) -> dict[str, Any]:
        return self.wire.request_value(request, copies)

    def model_response(self, raw: dict[str, Any]) -> ModelResponse:
        return ModelResponse(result=self.wire.messages(raw.get("result")), structured_response=self.wire.decode(raw.get("structured")))

    def model_response_value(self, response: Any) -> dict[str, Any]:
        if isinstance(response, AIMessage):
            return {"result": [self.wire.dump(response)]}
        commands = []
        if hasattr(response, "model_response") and hasattr(response, "command"):
            if response.command is not None:
                commands.append(self.command(response.command))
            response = response.model_response
        value = {"result": [self.wire.dump(m) for m in response.result], "commands": commands}
        if response.structured_response is not None:
            value["structured"] = self.wire.encode(response.structured_response)
        return value

    def wrap_model_call(self, params: dict[str, Any], next_: Callable[..., Any], copies: _Copies, request_copies: _Copies) -> Any:
        middleware = self.wire.decode(params["middleware"])
        # The shim's own wrappers only touch the system message. Reading the conversation for them costs as much as it
        # is long, at every model call, so theirs goes back to Blood as it came.
        hook = "awrap_model_call" if self.is_async else "wrap_model_call"
        helpers = ("_with_prompt",) if hasattr(middleware, "_with_prompt") else ()
        unread = _blood.leaves_conversation_alone(middleware, hook, *helpers)
        state = {} if unread else self.wire.state(params["state"], copies)
        raw = {**params["request"], "messages": []} if unread else params["request"]
        request = self.model_request(raw, state, request_copies)
        before = dict(state)

        def passed(req: ModelRequest) -> dict[str, Any]:
            value = self.model_request_value(req, request_copies) | self.replaced_state(req, state, before)
            if unread:
                value["messages"] = params["request"]["messages"]
            return value

        access = _StateAccess(lambda: state)

        def answered(response: Any) -> dict[str, Any]:
            value = self.model_response_value(response)
            if access.sent:
                value.setdefault("commands", []).insert(0, self.command(Command(update=access.sent)))
            return value

        if self.is_async:

            async def ahandler(req: ModelRequest) -> ModelResponse:
                return self.model_response(await next_(passed(req)))

            async def wrapped() -> dict[str, Any]:
                with access.within(self.run_config()):
                    response = await middleware.awrap_model_call(request, ahandler)
                return answered(response)

            return wrapped()

        def handler(req: ModelRequest) -> ModelResponse:
            return self.model_response(next_(passed(req)))

        with access.within(self.run_config()):
            response = middleware.wrap_model_call(request, handler)
        return answered(response)

    def tool_request(self, raw: dict[str, Any], state: dict[str, Any]) -> ToolCallRequest:
        tool = raw.get("tool")
        call = {**self.wire.decode(raw["call"]), "type": "tool_call"}
        return ToolCallRequest(
            tool_call=call,
            tool=self.wire.load_tool(tool) if tool else None,
            state=state,
            runtime=self.tool_runtime(state, call.get("id")),
        )

    def tool_request_value(self, request: Any) -> dict[str, Any]:
        call = {**request.tool_call, "args": self.wire.encode(request.tool_call.get("args"))}
        return {"call": call, "tool": self.wire.tool(request.tool) if request.tool is not None else None}

    def wrap_tool_call(self, params: dict[str, Any], next_: Callable[..., Any], copies: _Copies) -> Any:
        middleware = self.wire.decode(params["middleware"])
        state = self.wire.state(params["state"], copies)
        request = self.tool_request(params["request"], state)
        before = dict(state)

        def passed(req: Any) -> dict[str, Any]:
            return self.tool_request_value(req) | self.replaced_state(req, state, before)

        access = _StateAccess(lambda: state)

        def answered(result: Any) -> dict[str, Any]:
            return self.reply(self._with_sent(result, access))

        if self.is_async:

            async def ahandler(req: Any) -> Any:
                return self.tool_result(await next_(passed(req)))

            async def wrapped() -> dict[str, Any]:
                with access.within(self.run_config()):
                    result = await middleware.awrap_tool_call(request, ahandler)
                return answered(result)

            return wrapped()

        def handler(req: Any) -> Any:
            return self.tool_result(next_(passed(req)))

        with access.within(self.run_config()):
            result = middleware.wrap_tool_call(request, handler)
        return answered(result)

    def tool_result(self, raw: dict[str, Any]) -> Any:
        if "message" in raw:
            return self.wire.load(raw["message"])
        if "command" in raw:
            return self.load_command(raw["command"])
        if "many" in raw:
            return [self.tool_result(r) for r in raw["many"]]
        return None

    def load_command(self, raw: dict[str, Any]) -> Command:
        fields: dict[str, Any] = {"update": self.wire.state(raw.get("update") or {})}
        for key in ("goto", "resume", "graph"):
            if raw.get(key) is not None:
                fields[key] = self.wire.decode(raw[key])
        return Command(**fields)

    def reduce(self, params: dict[str, Any], _next: Callable[..., Any]) -> Any:
        reducer = self.wire.decode(params["reducer"])
        old = self.wire.decode(params["old"])
        write = self.wire.decode(params["write"])
        return self.wire.encode(reducer(old, write))

    async def _then(self, pending: Any, then: Callable[[Any], Any]) -> Any:
        return then(await pending)

    def structured_parse(self, params: dict[str, Any], _next: Callable[..., Any]) -> dict[str, Any]:
        spec = self.wire.decode(params["schema"])
        try:
            value = TypeAdapter(spec.schema).validate_python(self.wire.decode(params["data"]))
        except Exception as error:  # noqa: BLE001  # Whatever the schema's validators raise refuses the arguments.
            return {"error": str(error)}
        return {"value": self.wire.encode(value), "text": f"{value}"}

    def structured_error(self, params: dict[str, Any], _next: Callable[..., Any]) -> Any:
        """Whether the class in `handle_errors` matches the failure, or what its function answers."""
        handler = self.wire.decode(params["handler"])
        details = params["details"]
        reply = self.wire.load(details["ai_message"])
        if params["kind"] == "MultipleStructuredOutputsError":
            error: Exception = MultipleStructuredOutputsError(details["tool_names"], reply)
        else:
            error = StructuredOutputValidationError(details["tool_names"][0], ValueError(details["source"]), reply)
        if isinstance(handler, (type, tuple)):
            return isinstance(error, handler)
        return handler(error)

    def operations(self) -> dict[str, Callable[..., Any]]:
        ops: dict[str, Callable[..., Any]] = {
            "model.invoke": self.in_task(self.lent(self.model_invoke, 1)),
            "node.start": self.node_start,
            "node.end": self.node_end,
            "tool.invoke": self.in_task(self.lent(self.tool_invoke, 1)),
            "middleware.wrap_model_call": self.in_task(self.lent(self.wrap_model_call, 2)),
            "middleware.wrap_tool_call": self.in_task(self.lent(self.wrap_tool_call, 1)),
            "state.reduce": self.reduce,
            "structured.parse": self.structured_parse,
            "structured.error": self.structured_error,
            "review.when": self.in_task(self.review_when),
            "review.describe": self.in_task(self.review_describe),
            "checkpoint.load": self.checkpoint_load,
            "checkpoint.list": self.checkpoint_list,
            "checkpoint.save": self.lent(self.checkpoint_save, 1),
            "checkpoint.record": self.checkpoint_record,
            "video.extract": self.video_extract,
        }
        for hook in JUMPING_HOOKS:
            ops[f"middleware.{hook}"] = self.in_task(self.lent(self.hook(hook), 1))
        return ops

    def video_extract(self, params: dict[str, Any], _next: Any) -> dict[str, Any]:
        from deepagents.middleware.filesystem import _video_extract  # noqa: PLC0415  # That module imports this one.

        return _video_extract(params)

    def params(self, graph_input: Any, stream: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        limits = {key: self.config.get(key) for key in ("recursion_limit", "max_concurrency")}
        command = isinstance(graph_input, Command)
        return {
            "agent": self.agent.agent,
            "input": None if command else self.wire.update(graph_input),
            "command": self.command(graph_input) if command else None,
            "config": limits,
            "is_async": self.is_async,
            "thread": self.thread(),
            "video": self.agent.video,
            "rules": [vars(rule) for rule in self.agent.rules],
            "stream": stream,
            "follows": self.follows,
            "metadata": self.wire.encode(dict(self.config["metadata"])) if stream["modes"] or stream["outer"] else None,
            "tags": self.config.get("tags") or [],
            **{name: _names(options.get(name) or getattr(self.agent, f"{name}_nodes") or None) for name in ("interrupt_before", "interrupt_after")},
            "unported": [name for name in ("control",) if options.get(name) is not None],
        }

    def work(self, params: dict[str, Any]) -> None:
        self.answer = _blood.call("graph.invoke", host=self.wire.host, **params)

    async def awork(self, params: dict[str, Any]) -> None:
        self.answer = await _blood.acall("graph.invoke", host=self.wire.host, **params)

    @contextlib.contextmanager
    def closing(self, version: str) -> Iterator[None]:
        """Tell the callbacks how the run ended, once its reader has every event."""
        try:
            yield
        except BaseException as error:
            self.graph_run.on_chain_error(error)
            raise
        self.returned = self.result(self.answer, version)
        self.graph_run.on_chain_end(self.returned)

    @contextlib.asynccontextmanager
    async def aclosing(self, version: str) -> AsyncIterator[None]:
        try:
            yield
        except BaseException as error:
            await self.graph_run.on_chain_error(error)
            raise
        self.returned = self.result(self.answer, version)
        await self.graph_run.on_chain_end(self.returned)

    def result(self, answer: dict[str, Any], version: str) -> Any:
        values = None if answer["values"] is None else self.wire.state(answer["values"])
        if version == "v2":
            return GraphOutput(value=values, interrupts=self.wire.interrupts(answer["interrupts"]))
        return {**values, "__interrupt__": list(self.wire.interrupts(answer["interrupts"]))} if answer["interrupts"] else values

    def config_of(self, checkpoint_id: str | None) -> dict[str, Any] | None:
        if checkpoint_id is None:
            return None
        keys = {CONFIG_KEY_THREAD_ID: str(self.configurable[CONFIG_KEY_THREAD_ID]), CONFIG_KEY_CHECKPOINT_NS: "", CONFIG_KEY_CHECKPOINT_ID: checkpoint_id}
        return {"configurable": keys}

    def snapshot(self, answer: dict[str, Any] | None, config: dict[str, Any]) -> StateSnapshot:
        if answer is None:
            return StateSnapshot({}, (), config, None, None, None, (), ())
        tasks = tuple(
            PregelTask(
                id=t["id"],
                name=t["name"],
                path=tuple(t["path"]),
                error=t["error"],
                interrupts=self.wire.interrupts(t["interrupts"]),
                result=self.wire.state(t["result"]) if "result" in t else None,
            )
            for t in answer["tasks"]
        )
        return StateSnapshot(
            values=self.wire.state(answer["values"]),
            next=tuple(answer["next"]),
            config=self.config_of(answer["id"]),
            metadata=self.loaded.get(answer["id"], answer["metadata"]),
            created_at=answer["created_at"],
            parent_config=self.config_of(answer["parent"]),
            tasks=tasks,
            interrupts=self.wire.interrupts(answer["interrupts"]),
        )


class Agent(Runnable):
    """What `create_deep_agent` returns: the agent Blood assembled, and the objects it names."""

    # `CompiledStateGraph`'s stop points, which callers may assign.
    interrupt_before_nodes: Any = ()
    interrupt_after_nodes: Any = ()

    def __init__(self, wire: Wire, agent: dict[str, Any], store: Any, context_schema: type | None, checkpointer: Any = None, *, video: bool = False, rules: list[Any] | None = None, schemas: tuple[type, ...] = ()) -> None:
        self.wire = wire
        self.video = video
        self.rules = list(rules or [])
        self.agent = agent
        self.store = store
        self.context_schema = context_schema
        self.checkpointer = checkpointer
        self.config = wire.decode(agent["config"])
        self.name = agent["name"]
        self.schemas = schemas

    def with_config(self, config: dict[str, Any] | None = None, **kwargs: Any) -> Agent:
        """This agent with `config` under each call's own."""
        agent = copy.copy(self)
        agent.config = merge_configs(self.config, config, kwargs)
        return agent

    def get_name(self, suffix: str | None = None, *, name: str | None = None) -> str:
        return super().get_name(suffix, name=name or self.name or "LangGraph")

    @functools.cached_property
    def shape(self) -> dict[str, Any]:
        return _blood.call("graph.shape", host=self.wire.host, agent=self.agent)

    @property
    def stream_channels(self) -> list[str]:
        return self.shape["stream_channels"]

    @property
    def output_channels(self) -> list[str]:
        return self.shape["output_channels"]

    @property
    def input_channels(self) -> str:
        return self.shape["input_channels"]

    @property
    def channels(self) -> dict[str, Any]:
        """LangGraph's channel objects, of the kinds Blood gives the state's keys."""
        kinds: dict[str, Callable[[Any], Any]] = {
            "last": lambda _reducer: LastValue(Any),
            "ephemeral": lambda _reducer: EphemeralValue(Any),
            "untracked": lambda _reducer: UntrackedValue(Any),
            "messages": lambda _reducer: BinaryOperatorAggregate(list, add_messages),
            "messages_delta": lambda _reducer: DeltaChannel(_messages_delta_reducer, list),
            "fold": lambda reducer: BinaryOperatorAggregate(dict, reducer),
            "delta": lambda reducer: DeltaChannel(reducer, dict),
        }
        out = {c["key"]: kinds[c["kind"]](self.wire.decode(c["tag"]) or operator.or_) for c in self.agent["channels"]}
        out |= {self.input_channels: EphemeralValue(Any), "__pregel_tasks": Topic(Any, accumulate=False)}
        out |= {f"branch:to:{name}": EphemeralValue(Any) for name in self.shape["nodes"][1:]}
        for key, channel in out.items():
            channel.key = key
        return out

    def get_graph(self, config: dict[str, Any] | None = None, *, xray: int | bool = False) -> Graph:
        graph = Graph()
        for name, node in self.nodes.items():
            tools = list(node.bound.tools_by_name) if name == "tools" else []
            graph.add_node(RunnableLambda(lambda value: value, name=name), name, metadata={"__tools": tools} if tools else None)
        graph.add_node(None, "__end__")
        for edge in self.shape["edges"]:
            graph.add_edge(graph.nodes[edge["source"]], graph.nodes[edge["target"]], None, edge["conditional"])
        return graph

    def _jsonschema(self, name: str, keys: list[str]) -> dict[str, Any]:
        hints = {k: v for schema in self.schemas for k, v in typing.get_type_hints(schema, include_extras=True).items()}
        return TypeAdapter(TypedDict(name, {k: hints.get(k, Any) for k in keys})).json_schema()

    def get_input_jsonschema(self, config: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._jsonschema("InputSchema", self.shape["input_keys"])

    def get_output_jsonschema(self, config: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._jsonschema("OutputSchema", self.shape["output_channels"])

    @property
    def nodes(self) -> dict[str, Any]:
        """The nodes by name. The tool node has its tools: this package's objects, and for the filesystem tools Blood runs under permission
        rules, tools of a `FilesystemMiddleware` declaring those rules."""
        from deepagents.middleware.filesystem import FilesystemMiddleware  # noqa: PLC0415  # That module imports this one.

        declared = {t.name: t for t in FilesystemMiddleware(permissions=self.rules or None).tools}
        tools = {}
        for tool in self.agent["node_tools"]:
            if tool["tag"] is not None:
                tools[tool["name"]] = self.wire.decode(tool["tag"])
            elif tool["name"] in declared:
                tools[tool["name"]] = declared[tool["name"]]
        node = SimpleNamespace(_tools_by_name=tools, tools_by_name=tools)
        return {name: SimpleNamespace(bound=node if name == "tools" else None) for name in self.shape["nodes"]}

    @contextlib.contextmanager
    def _session(self, config: dict[str, Any] | None, context: Any = None, *, is_async: bool) -> Iterator[Session]:
        session = Session(self, config, context, is_async=is_async)
        session.wire.host.operations = session.operations()
        try:
            yield session
        finally:
            session.wire.host.operations.clear()

    def _streamed(self, stream_mode: Any, output_keys: Any, version: str, options: dict[str, Any]) -> dict[str, Any] | None:
        """The arguments of the stream an `invoke` gathers when it asks for more than the state at the end."""
        if stream_mode == "values" and output_keys is None and not options.get("print_mode") and not options.get("subgraphs"):
            return None
        modes = ["updates", "values"] if stream_mode == "values" and version != "v2" else stream_mode
        return {**options, "stream_mode": modes, "output_keys": self.output_channels if output_keys is None else output_keys, "version": version}

    def invoke(
        self, input: Any, config: dict[str, Any] | None = None, *, context: Any = None, stream_mode: Any = "values", output_keys: Any = None, version: str = "v1", **options: Any  # noqa: A002
    ) -> Any:
        if (streamed := self._streamed(stream_mode, output_keys, version, options)) is not None:
            return _gathered(list(self.stream(input, config, context=context, **streamed)), stream_mode, version)
        with self._session(config, context, is_async=False) as run:
            run.begin(input)
            with run.closing(version):
                run.work(run.params(input, run.stream_params(), options))
            return run.returned

    async def ainvoke(
        self, input: Any, config: dict[str, Any] | None = None, *, context: Any = None, stream_mode: Any = "values", output_keys: Any = None, version: str = "v1", **options: Any  # noqa: A002
    ) -> Any:
        if (streamed := self._streamed(stream_mode, output_keys, version, options)) is not None:
            return _gathered([c async for c in self.astream(input, config, context=context, **streamed)], stream_mode, version)
        with self._session(config, context, is_async=True) as run:
            await run.begin(input)
            async with run.aclosing(version):
                await run.awork(run.params(input, run.stream_params(), options))
            return run.returned

    def _plan(self, run: Session, stream_mode: Any, print_mode: Any, subgraphs: bool, debug: bool | None, version: str, config: dict[str, Any] | None) -> None:  # noqa: FBT001
        run.plan = _blood.call(
            "graph.stream_plan",
            stream_mode=list(stream_mode) if isinstance(stream_mode, (list, tuple, set)) else stream_mode,
            listed=isinstance(stream_mode, list),
            print_mode=print_mode if isinstance(print_mode, str) else list(print_mode),
            nested=CONFIG_KEY_TASK_ID in ((config or {}).get("configurable") or {}),
            subgraphs=subgraphs,
            debug=bool(debug),
            version=version,
        )

    def stream(
        self,
        input: Any,  # noqa: A002
        config: dict[str, Any] | None = None,
        *,
        context: Any = None,
        stream_mode: Any = None,
        print_mode: Any = (),
        output_keys: Any = None,
        subgraphs: bool = False,
        debug: bool | None = None,
        version: str = "v1",
        **kwargs: Any,
    ) -> Iterator[Any]:
        with self._session(config, context, is_async=False) as run:
            self._plan(run, stream_mode, print_mode, subgraphs, debug, version, config)
            run.begin(input, output_keys)
            reader = _stream.Reader()
            if run.events is not None:
                run.events.put = reader.events.put
            run.wire.host.operations["stream.pause"] = reader.pause
            params = run.params(input, run.stream_params(output_keys, every_key=output_keys is None, paced=True), kwargs)
            with run.closing(version), contextlib.closing(reader.read(lambda: run.work(params))) as events:
                for event in events:
                    yield from _stream.shown(run.plan, event)

    async def astream(
        self,
        input: Any,  # noqa: A002
        config: dict[str, Any] | None = None,
        *,
        context: Any = None,
        stream_mode: Any = None,
        print_mode: Any = (),
        output_keys: Any = None,
        subgraphs: bool = False,
        debug: bool | None = None,
        version: str = "v1",
        **kwargs: Any,
    ) -> AsyncIterator[Any]:
        with self._session(config, context, is_async=True) as run:
            self._plan(run, stream_mode, print_mode, subgraphs, debug, version, config)
            await run.begin(input, output_keys)
            reader = _stream.AsyncReader(live=run.plan["live"])
            if run.events is not None:
                run.events.put = reader.put
            run.wire.host.operations["stream.pause"] = reader.pause
            params = run.params(input, run.stream_params(output_keys, every_key=output_keys is None, paced=True), kwargs)
            async with run.aclosing(version), contextlib.aclosing(reader.read(run.awork(params))) as events:
                async for event in events:
                    for item in _stream.shown(run.plan, event):
                        yield item

    def get_state(self, config: dict[str, Any]) -> StateSnapshot:
        with self._session(config, is_async=False) as run:
            return run.snapshot(_blood.call("graph.get_state", host=run.wire.host, agent=self.agent, thread=run.thread()), config)

    async def aget_state(self, config: dict[str, Any]) -> StateSnapshot:
        with self._session(config, is_async=True) as run:
            return run.snapshot(await _blood.acall("graph.get_state", host=run.wire.host, agent=self.agent, thread=run.thread()), config)

    def _history_params(
        self, run: Session, filter: dict[str, Any] | None, before: dict[str, Any] | None, limit: int | None  # noqa: A002
    ) -> dict[str, Any]:
        before_id = None if before is None else before["configurable"].get(CONFIG_KEY_CHECKPOINT_ID)
        return {"agent": self.agent, "thread": run.thread(), "filter": run.wire.encode(filter), "before": before_id, "limit": limit}

    def get_state_history(
        self,
        config: dict[str, Any],
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002
        before: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> Iterator[StateSnapshot]:
        with self._session(config, is_async=False) as run:
            params = self._history_params(run, filter, before, limit)
            found = [run.snapshot(s, config) for s in _blood.call("graph.get_state_history", host=run.wire.host, **params)]
        yield from found

    async def aget_state_history(
        self,
        config: dict[str, Any],
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002
        before: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[StateSnapshot]:
        with self._session(config, is_async=True) as run:
            params = self._history_params(run, filter, before, limit)
            found = [run.snapshot(s, config) for s in await _blood.acall("graph.get_state_history", host=run.wire.host, **params)]
        for snapshot in found:
            yield snapshot

    def update_state(self, config: dict[str, Any], values: Any, as_node: str | None = None) -> dict[str, Any] | None:
        with self._session(config, is_async=False) as run:
            params = {"agent": self.agent, "thread": run.thread(), "values": run.wire.update(values or {}), "as_node": as_node}
            return run.config_of(_blood.call("graph.update_state", host=run.wire.host, **params))

    async def aupdate_state(self, config: dict[str, Any], values: Any, as_node: str | None = None) -> dict[str, Any] | None:
        with self._session(config, is_async=True) as run:
            params = {"agent": self.agent, "thread": run.thread(), "values": run.wire.update(values or {}), "as_node": as_node}
            return run.config_of(await _blood.acall("graph.update_state", host=run.wire.host, **params))
