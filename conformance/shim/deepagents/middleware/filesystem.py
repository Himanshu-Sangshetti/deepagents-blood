"""`deepagents.middleware.filesystem`, answered by Blood. Declarations and marshalling only."""

from __future__ import annotations

import base64
import warnings
from contextvars import ContextVar
from collections.abc import Awaitable, Callable, Mapping
from copy import copy
from dataclasses import asdict, dataclass, replace
from typing import Annotated, Any, Literal, NotRequired

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ExtendedModelResponse,
    ModelRequest,
    PrivateStateAttr,
    TracePolicy,
    omit_payload,
)
from langchain.tools import ToolRuntime
from langchain_core.exceptions import ModelInvalidRequestError
from langchain_core.messages import AnyMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.channels.delta import DeltaChannel
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.types import Command
from pydantic import AfterValidator, BaseModel, Field, create_model
from pydantic_core import PydanticKnownError

from langgraph.graph.message import REMOVE_ALL_MESSAGES  # noqa: F401

from deepagents import _blood, _stubs
from deepagents._api.deprecation import warn_deprecated
from deepagents.backends.protocol import BackendProtocol, FileData
from deepagents.backends.state import StateBackend
from deepagents.backends.utils import MAX_VIDEO_INPUT_BYTES
from deepagents.middleware._fs_host import GLOB_WORKERS as _SYNC_GLOB_WORKERS  # noqa: F401
from deepagents.middleware._fs_host import GlobPool, Held, answering, describe, made, operations
from deepagents.middleware._video import VideoExtractionError, extract_video_frames, video_dependencies_available


def _call(name: str, /, **params: Any) -> Any:
    return _blood.call(f"middleware.filesystem.{name}", **params)


globals().update(_call("constants"))
_missing = _stubs.attribute(__name__)


def __getattr__(name: str) -> Any:
    if name.startswith("TOO_LARGE_"):
        legacy = _call("legacy_template", name=name)
        warn_deprecated(**legacy["warning"])
        return legacy["text"]
    return _missing(name)


FilesystemOperation = Literal["read", "write"]
FsToolName = Literal["ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute"]


@dataclass
class FilesystemPermission:
    operations: list[FilesystemOperation]
    paths: list[str]
    mode: Literal["allow", "deny", "interrupt"] = "allow"

    def __post_init__(self) -> None:
        _blood.call("middleware.permissions.check_rule", **vars(self))


def _with_rules(method: str, rules: list[FilesystemPermission], backend: object = None, **params: Any) -> Any:
    return _blood.call(
        f"middleware.{method}", rules=[vars(rule) for rule in rules], backend=None if backend is None else describe(backend), **params
    )


def _check_fs_permission(rules, operation, path):
    return _with_rules("permissions.check", rules, operation=operation, path=path)


def _resolve_real_path(backend, path):
    return _with_rules("permissions.resolve", [], backend, path=path)


def _permission_error(rules, operation, backend, validated_path):
    return _with_rules("permissions.permission_error", rules, backend, operation=operation, path=validated_path)


def _resolved_permission_error(rules, operation, backend, validated_path):
    return _with_rules("permissions.resolved_error", rules, backend, operation=operation, path=validated_path)


def _delete_permission_error(rules, backend, validated_path, *, has_descendants):
    return _with_rules(
        "permissions.delete_error", rules, backend, path=validated_path, has_descendants=has_descendants
    )


def _is_denied(rules, operation, path, backend, scope=None):
    return _with_rules("permissions.is_denied", rules, backend, operation=operation, path=path, scope=scope)


def _bulk_scope(rules, backend, path, pattern=None):
    return _with_rules("fs_interrupt.bulk_scope", rules, backend, path=path, pattern=pattern)


def _descendants_params(backend, target, permissions_configured, is_async):
    host = _blood.Host()
    host.operations = operations(host, backend, GlobPool(), is_async=is_async)
    return {"host": host, "path": target, "permissions_configured": permissions_configured}


def _delete_target_may_have_descendants(backend, target, *, permissions_configured):
    params = _descendants_params(backend, target, permissions_configured, is_async=False)
    return _blood.call("middleware.permissions.may_have_descendants", **params)


async def _adelete_target_may_have_descendants(backend, target, *, permissions_configured):
    params = _descendants_params(backend, target, permissions_configured, is_async=True)
    return await _blood.acall("middleware.permissions.may_have_descendants", **params)


def _find_delete_deny_patterns(rules, target, *, has_descendants=True):
    return _with_rules("permissions.delete_denials", rules, path=target, has_descendants=has_descendants)


def _filter_paths_by_permission(rules, operation, paths, *, backend=None):
    return _with_rules("permissions.filter", rules, backend, operation=operation, items=paths)


def _filter_file_infos_by_permission(rules, infos, *, operation, backend=None, scope=None):
    return _with_rules("permissions.filter", rules, backend, operation=operation, items=infos, scope=scope)


def _filter_grep_matches_by_permission(rules, matches, *, operation, backend=None, scope=None):
    return _with_rules("permissions.filter", rules, backend, operation=operation, items=matches, scope=scope)


def _apply_permissions_to_ls_results(rules, entries, *, backend=None, scope=None):
    return _with_rules("permissions.result_paths", rules, backend, items=entries, scope=scope)


def _apply_permissions_to_glob_results(rules, matches, *, backend=None, scope=None):
    return _with_rules("permissions.result_paths", rules, backend, items=matches, scope=scope)


def _all_paths_scoped_to_routes(rules, backend):
    return _with_rules("permissions.scoped_to_routes", rules, backend)


def supports_execution(backend: BackendProtocol) -> bool:
    return _call("supports_execution", backend=describe(backend))


def _route_host_path_prompt(backend: BackendProtocol) -> str:
    return _call("route_prompt", backend=describe(backend))


def _format_glob_tool_result(paths: list[str], *, truncated: bool, truncation_reason: str | None = None) -> str:
    return _call("glob_text", paths=paths, truncated=truncated, truncation_reason=truncation_reason)


def _move_media_results_after_tool_results(messages: list[AnyMessage]) -> list[AnyMessage]:
    held = Held()
    return held.get_all(_call("media_after_results", messages=held.put_all(messages)))


def _build_truncated_human_message(message: HumanMessage, file_path: str) -> HumanMessage:
    held = Held()
    return held.get(_call("truncated_human", message=held.put(message), file_path=file_path))


def _file_data_delta_reducer(left: dict[str, Any] | None, values: list[dict[str, Any]]) -> dict[str, Any]:
    return _call("merge_files", old=left, writes=values)


class FilesystemState(AgentState):
    files: Annotated[NotRequired[dict[str, FileData]], DeltaChannel(_file_data_delta_reducer, snapshot_frequency=50)]  # ty: ignore[invalid-argument-type]


class _BlobPayloadState(AgentState):
    _blob_payloads: NotRequired[Annotated[dict[str, str], UntrackedValue(dict, guard=False), PrivateStateAttr]]


class _FilesystemBlobPayloadState(FilesystemState, _BlobPayloadState):
    pass


_KINDS = {"string": str, "integer": int, "boolean": bool, "output_mode": Literal["files_with_matches", "content", "count"]}


def _positive(tool: str, name: str) -> AfterValidator:
    """Blood's check of one argument, raised as pydantic raises its own."""

    def check(value: int) -> int:
        if _call("check_argument", tool=tool, ignore_case=True, argument=name, value=value)["error"] is not None:
            raise PydanticKnownError("greater_than", {"gt": 0})
        return value

    return AfterValidator(check)


def _schema(title: str, tool: str, args: list[dict[str, Any]]) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for arg in args:
        kind = _KINDS[arg["kind"]]
        if arg["positive"]:
            kind = Annotated[kind, Field(json_schema_extra={"exclusiveMinimum": 0}), _positive(tool, arg["name"])]
        kind = kind | None if arg["nullable"] else kind
        fields[arg["name"]] = (kind, Field(default=arg.get("default", ...), description=arg["help"]))
    return create_model(title, **fields)


GrepSchema = _schema("GrepSchema", "grep", _call("schema", tool="grep", ignore_case=True))


def _read_header(fields):
    return _call("read_header", fields=list(fields))


def _answered(reply: dict[str, Any]) -> ToolMessage | Command:
    """A tool's answer: one message, or a video read's message and the frames after it."""
    if "messages" in reply:
        return Command(update={"messages": [made(message) for message in reply["messages"]]})
    return made(reply)


def _video_extract(params: dict[str, Any], _next: Any = None) -> dict[str, Any]:
    """`extract_video_frames` for Blood. Its own error is an answer; any other passes through."""
    content = base64.b64decode(params.pop("content"))
    try:
        return {"blocks": extract_video_frames(content, **params)}
    except VideoExtractionError as error:
        return {"error": str(error)}


class FilesystemMiddleware(AgentMiddleware):
    """Gives an agent the filesystem tools, and `execute` when its backend can run commands."""

    trace_policy = TracePolicy(process_inputs=omit_payload)

    def __init__(
        self,
        *,
        backend: BackendProtocol | None = None,
        system_prompt: str | None = None,
        custom_tool_descriptions: Mapping[str, str] | None = None,
        tool_token_limit_before_evict: int | None = 20000,
        human_message_token_limit_before_evict: int | None = 50000,
        max_execute_timeout: int = 3600,
        grep_max_count: int | None = 1000,
        tools: list[FsToolName] | Literal["all"] | None = None,
        offload_binary_content: bool = False,
        permissions: list[FilesystemPermission] | None = None,
        _permissions: list[FilesystemPermission] | None = None,
    ) -> None:
        both = permissions is not None and _permissions is not None
        if _permissions is not None and not both:
            warn_deprecated(**_call("deprecated_permissions"))
            permissions = _permissions
        self.backend = backend if backend is not None else StateBackend()
        self._permissions = list(permissions or [])
        self._custom_system_prompt = system_prompt
        self._custom_tool_descriptions = custom_tool_descriptions or {}
        self._tool_token_limit_before_evict = tool_token_limit_before_evict
        self._human_message_token_limit_before_evict = human_message_token_limit_before_evict
        self._max_execute_timeout = max_execute_timeout
        self._grep_max_count = grep_max_count
        self._enabled_tools = tools
        self._offload_binary_content = offload_binary_content
        self._video = video_dependencies_available()
        self._globs = GlobPool()
        self._glob_executor = self._globs.executor
        made = self._configure(both_permissions=both)
        if "warning" in made:
            warnings.warn(made["warning"], stacklevel=2)
        self._offload_binary_content = made["offload_binary_content"]
        self.state_schema = _FilesystemBlobPayloadState if made["uses_state"] else _BlobPayloadState
        self._large_tool_results_prefix = made["large_tool_results"]
        self._conversation_history_prefix = made["conversation_history"]
        self._blobs_prefix = made["blobs"]

    def _configure(self, **params: Any) -> dict[str, Any]:
        """Let Blood check the arguments and word the tools."""
        made = _call("configure", config=self._config(), **params)
        self.tools = [self._tool(tool) for tool in made["tools"]]
        return made

    def _with_permissions(self, permissions: list[FilesystemPermission]) -> FilesystemMiddleware:
        configured = copy(self)
        configured._permissions = list(permissions)
        configured._configure()
        return configured

    def _config(self) -> dict[str, Any]:
        factory = callable(self.backend) and not isinstance(self.backend, BackendProtocol)
        return {
            "backend": {} if factory else describe(self.backend),
            "backend_is_factory": factory,
            "rules": [vars(rule) for rule in self._permissions],
            "system_prompt": self._custom_system_prompt,
            "custom_tool_descriptions": dict(self._custom_tool_descriptions),
            "tool_token_limit_before_evict": self._tool_token_limit_before_evict,
            "human_message_token_limit_before_evict": self._human_message_token_limit_before_evict,
            "max_execute_timeout": self._max_execute_timeout,
            "grep_max_count": self._grep_max_count,
            "tools": self._enabled_tools,
            "offload_binary_content": self._offload_binary_content,
            "glob_timeout": GLOB_TIMEOUT,  # noqa: F821
            "video": self._video,
            "max_video_bytes": MAX_VIDEO_INPUT_BYTES,
        }

    def _request(self, name: str, /, *, is_async: bool = False, **params: Any) -> tuple[str, dict[str, Any]]:
        host = _blood.Host()
        host.operations = {**operations(host, self.backend, self._globs, is_async=is_async), "video.extract": _video_extract}
        return f"middleware.filesystem.{name}", {"host": host, "config": self._config(), **params}

    def _ask(self, name: str, /, **params: Any) -> Any:
        method, params = self._request(name, **params)
        return _blood.call(method, **params)

    async def _aask(self, name: str, /, **params: Any) -> Any:
        method, params = self._request(name, is_async=True, **params)
        return await _blood.acall(method, **params)

    def _tool(self, tool: dict[str, Any]) -> BaseTool:
        def run(runtime: ToolRuntime[None, FilesystemState], **args: Any) -> ToolMessage:
            """Run the tool."""
            return _answered(self._ask("run_tool", name=tool["name"], args=args, tool_call_id=runtime.tool_call_id))

        async def arun(runtime: ToolRuntime[None, FilesystemState], **args: Any) -> ToolMessage:
            """Run the tool."""
            return _answered(await self._aask("run_tool", name=tool["name"], args=args, tool_call_id=runtime.tool_call_id))

        return StructuredTool.from_function(
            name=tool["name"],
            description=tool["description"],
            func=run,
            coroutine=arun,
            infer_schema=False,
            args_schema=_schema(tool["title"], tool["name"], tool["args"]),
        )

    # Around the model

    @staticmethod
    def _tool_name(tool: object) -> str | None:
        if isinstance(tool, dict):
            return tool.get("name")
        return getattr(tool, "name", None)

    def _filter_unsupported_tools_and_apply_prompt(self, request: ModelRequest) -> ModelRequest:
        tools = list(request.tools)
        offer = self._ask("offer", tools=_tools_value(tools))
        changes: dict[str, Any] = {}
        if offer["tools"] is not None:
            changes["tools"] = _tools(tools, offer["tools"])
        if offer["prompt"]:
            held = Held()
            system = None if request.system_message is None else held.put(request.system_message)
            changes["system_message"] = held.get(_call("append_system", system=system, text=offer["prompt"]))
        return request.override(**changes) if changes else request

    def _with_filtered_grep_description(self, tools: list[Any], *, include_execution: bool) -> list[Any]:
        changed = self._ask("reword_grep", tools=_tools_value(tools), include_execution=include_execution)
        return tools if changed is None else _tools(tools, changed)

    def _with_filtered_execute_description(self, tools: list[Any], *, visible_search_tools: set[str]) -> list[Any]:
        changed = self._ask("reword_execute", tools=_tools_value(tools), visible=sorted(visible_search_tools))
        return tools if changed is None else _tools(tools, changed)

    def _interpret_capture_output(self, offload: Any, capture_path: str, tool_call_id: str) -> str:
        return _call("captured_text", offload=asdict(offload), path=capture_path, tool_call_id=tool_call_id)

    def _model_params(self, request: ModelRequest, held: Held) -> dict[str, Any]:
        value = {
            "messages": held.put_all(request.messages),
            "system": None if request.system_message is None else held.put(request.system_message),
            "tools": _tools_value(request.tools),
        }
        state = request.state if self._offload_binary_content else {}
        return {
            "request": value,
            "state_messages": held.put_all(state.get("messages", [])),
            "payloads": state.get(_BLOB_PAYLOADS_KEY),  # noqa: F821
        }

    @staticmethod
    def _changed(request: ModelRequest, held: Held, value: dict[str, Any]) -> ModelRequest:
        """The request Blood sends on, with everything it left alone as it was."""
        changes: dict[str, Any] = {}
        messages = held.get_all(value["messages"])
        if len(messages) != len(request.messages) or any(a is not b for a, b in zip(messages, request.messages, strict=True)):
            changes["messages"] = messages
        system = held.get(value["system"]) if value["system"] else None
        if system is not request.system_message:
            changes["system_message"] = system
        tools = _tools(request.tools, value["tools"])
        if len(tools) != len(request.tools) or any(a is not b for a, b in zip(tools, request.tools, strict=True)):
            changes["tools"] = tools
        return request.override(**changes) if changes else request

    @staticmethod
    def _response(response: Any, held: Held, update: dict[str, Any] | None) -> Any:
        if update is None:
            return response
        if "messages" in update:
            update["messages"] = held.get_all(update["messages"])
        return ExtendedModelResponse(model_response=response, command=Command(update=update))

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Any]) -> Any:
        held, responses = Held(), []
        method, params = self._request("model_call", **self._model_params(request, held))
        host = params["host"]
        host.operations["next_model"] = answering(
            host, lambda v: handler(self._changed(request, held, v)), responses.append, ModelInvalidRequestError
        )
        update = _blood.call(method, **params)
        return self._response(responses[-1], held, update)

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]) -> Any:
        held, responses = Held(), []
        method, params = self._request("model_call", is_async=True, **self._model_params(request, held))
        host = params["host"]
        host.operations["next_model"] = answering(
            host, lambda v: handler(self._changed(request, held, v)), responses.append, ModelInvalidRequestError
        )
        update = await _blood.acall(method, **params)
        return self._response(responses[-1], held, update)

    def _check_eviction_needed(self, messages: list[AnyMessage]) -> tuple[bool, list[int]]:
        return tuple(self._ask("eviction_needed", messages=Held().put_all(messages)))

    def _apply_eviction_and_truncate(self, messages: list[AnyMessage], evicted: dict[int, str]) -> tuple[list[AnyMessage], Command | None]:
        held = Held()
        stored = [{"at": at, "path": path} for at, path in evicted.items()]
        shown, tagged = self._ask("shorten_evicted", messages=held.put_all(messages), evicted=stored)
        return held.get_all(shown), Command(update={"messages": held.get_all(tagged)}) if tagged else None

    # Around a tool

    @staticmethod
    def _result_value(result: Any, held: Held) -> dict[str, Any]:
        if isinstance(result, ToolMessage):
            return {"message": held.put(result)}
        if isinstance(result, Command):
            messages = (result.update or {}).get("messages", [])
            return {"command": {"update": {"messages": held.put_all(messages)}}}
        return {"unexpected": type(result).__name__}

    @staticmethod
    def _result(result: Any, held: Held, value: dict[str, Any]) -> Any:
        """What Blood made of `result`. Only its messages crossed, so a command keeps the rest."""
        if "message" in value:
            return held.get(value["message"])
        if "command" in value and result.update is not None:
            messages = held.get_all(value["command"]["update"].get("messages", []))
            return replace(result, update={**result.update, "messages": messages})
        return result

    def _intercept_large_tool_result(self, tool_result: ToolMessage | Command) -> ToolMessage | Command:
        held = Held()
        value = self._result_value(tool_result, held)
        return self._result(tool_result, held, self._ask("evict_reply", reply=value))

    async def _aintercept_large_tool_result(self, tool_result: ToolMessage | Command) -> ToolMessage | Command:
        held = Held()
        value = self._result_value(tool_result, held)
        return self._result(tool_result, held, await self._aask("evict_reply", reply=value))

    @staticmethod
    def _tool_params(request: Any, held: Held) -> dict[str, Any]:
        messages = request.state.get("messages") if isinstance(request.state, Mapping) else None
        call = {key: request.tool_call.get(key) for key in ("name", "args", "id")}
        return {"request": {"call": call}, "messages": held.put_all(messages or [])}

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        held, results = Held(), [None]
        method, params = self._request("tool_call", **self._tool_params(request, held))

        def next_tool(_params: Any, _next: Any) -> Any:
            results.append(handler(request))
            return self._result_value(results[-1], held)

        params["host"].operations["next_tool"] = next_tool
        token = _TOOL_BLOB_STORE.set(self)
        try:
            value = _blood.call(method, **params)
        finally:
            _TOOL_BLOB_STORE.reset(token)
        return self._result(results[-1], held, value)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        held, results = Held(), [None]
        method, params = self._request("tool_call", is_async=True, **self._tool_params(request, held))

        async def next_tool(_params: Any, _next: Any) -> Any:
            results.append(await handler(request))
            return self._result_value(results[-1], held)

        params["host"].operations["next_tool"] = next_tool
        token = _TOOL_BLOB_STORE.set(self)
        try:
            value = await _blood.acall(method, **params)
        finally:
            _TOOL_BLOB_STORE.reset(token)
        return self._result(results[-1], held, value)


def _tools_value(tools: Any) -> list[dict[str, Any]]:
    """Names and descriptions. Only a description Blood may rewrite crosses."""
    out = []
    for at, tool in enumerate(tools):
        known = isinstance(tool, (BaseTool, dict))
        description = (tool.get("description") if isinstance(tool, dict) else tool.description) if known else None
        out.append({"name": FilesystemMiddleware._tool_name(tool) or "", "description": description or "", "tag": at})
    return out


def _tools(tools: Any, value: list[dict[str, Any]]) -> list[Any]:
    sent = _tools_value(tools)
    out = []
    for v in value:
        tool = tools[v["tag"]]
        if v["description"] != sent[v["tag"]]["description"]:
            changed = {"description": v["description"]}
            tool = {**tool, **changed} if isinstance(tool, dict) else tool.model_copy(update=changed)
        out.append(tool)
    return out


# The filesystem middleware whose tool wrapper is running, whose backend holds offloaded media.
_TOOL_BLOB_STORE: ContextVar[FilesystemMiddleware | None] = ContextVar("_TOOL_BLOB_STORE", default=None)


def _hydrate_tool_messages(messages: list[Any], cache: dict[str, str]) -> list[Any]:
    """Restore media on demand from the enclosing filesystem tool wrapper."""
    store, held = _TOOL_BLOB_STORE.get(), Held()
    if store is None:
        return messages
    return held.get_all(store._ask("hydrate", messages=held.put_all(messages), payloads=cache))


async def _ahydrate_tool_messages(messages: list[Any], cache: dict[str, str]) -> list[Any]:
    store, held = _TOOL_BLOB_STORE.get(), Held()
    if store is None:
        return messages
    return held.get_all(await store._aask("hydrate", messages=held.put_all(messages), payloads=cache))
