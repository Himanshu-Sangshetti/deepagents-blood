"""`deepagents.middleware.async_subagents`, answered by Blood. Declarations and marshalling only; see `_agent.py`."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langchain.agents.middleware.types import AgentMiddleware, AgentState, ModelRequest, ModelResponse, TracePolicy, hook_config, omit_payload
from langchain.tools import ToolRuntime
from langchain_core._api.beta_decorator import warn_beta
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.types import Command
from langgraph_sdk import get_client, get_sync_client
from langsmith.run_helpers import get_current_run_tree
from pydantic import BaseModel, Field

from deepagents import _blood, _stubs
from deepagents.middleware._utils import append_to_system_message
from deepagents.middleware.filesystem import NUM_CHARS_PER_TOKEN, _BLOB_PAYLOADS_KEY, _ahydrate_tool_messages, _hydrate_tool_messages
from deepagents.middleware.summarization import SUMMARIZATION_EVENT_KEY, _DeepAgentsSummarizationMiddleware  # noqa: F401

_PREFIX = "middleware.async_subagents."
_PULL_TIMEOUT_SECONDS = 5

__getattr__ = _stubs.attribute(__name__)


class TaskEvent(TypedDict):
    """How an async subagent's task ended or paused, as reported to the agent that started it."""

    task_id: str
    agent_name: str
    status: Literal["success", "error", "timeout", "cancelled", "waiting"]
    run_id: NotRequired[str]


class AsyncSubAgent(TypedDict):
    """Specification for an async subagent running on a remote Agent Protocol server."""

    name: str
    description: str
    graph_id: str
    url: NotRequired[str]
    headers: NotRequired[dict[str, str]]
    webhook: NotRequired[str]
    update_strategy: NotRequired[Literal["interrupt", "enqueue"]]
    notify_parent: NotRequired[bool]
    mode: NotRequired[Literal["isolated", "fork"]]


class AsyncTask(TypedDict):
    """A tracked async subagent task persisted in agent state."""

    task_id: str
    agent_name: str
    thread_id: str
    run_id: str
    superseded_run_ids: NotRequired[list[str]]
    status: str
    created_at: str
    last_checked_at: str
    last_updated_at: str


def _tasks_reducer(existing: dict[str, AsyncTask] | None, update: dict[str, AsyncTask]) -> dict[str, AsyncTask]:
    return _blood.call(_PREFIX + "merge_tasks", existing=existing or {}, update=update)


class AsyncSubAgentState(AgentState):
    """State extension for async subagent task tracking."""

    async_tasks: Annotated[NotRequired[dict[str, AsyncTask]], _tasks_reducer]


class StartAsyncTaskSchema(BaseModel):
    """Input schema for the `start_async_task` tool."""

    description: str = Field(description="A detailed description of the task for the async subagent to perform.")
    subagent_type: str = Field(description="The type of async subagent to use. Must be one of the available types listed in the tool description.")


class CheckAsyncTaskSchema(BaseModel):
    """Input schema for the `check_async_task` tool."""

    task_id: str = Field(description="The exact task_id string returned by start_async_task. Pass it verbatim.")


class UpdateAsyncTaskSchema(BaseModel):
    """Input schema for the `update_async_task` tool."""

    task_id: str = Field(description="The exact task_id string returned by start_async_task. Pass it verbatim.")
    message: str = Field(description="Follow-up instructions or context to send to the subagent.")


class CancelAsyncTaskSchema(BaseModel):
    """Input schema for the `cancel_async_task` tool."""

    task_id: str = Field(description="The exact task_id string returned by start_async_task. Pass it verbatim.")


class ListAsyncTasksSchema(BaseModel):
    """Input schema for the `list_async_tasks` tool."""

    status_filter: Literal["running", "pending", "waiting", "success", "error", "cancelled", "all"] | None = Field(
        default=None,
        description="Filter tasks by status. One of: 'running', 'pending', 'waiting', 'success', 'error', 'cancelled', 'all'. Defaults to 'all'.",
    )


def _resolve_headers(spec: AsyncSubAgent) -> dict[str, str]:
    return _blood.call(_PREFIX + "headers", spec=dict(spec))


def _notification_message(update: dict[str, Any]) -> dict[str, Any]:
    return _blood.call(_PREFIX + "notification", host=_blood.Host(), update=update, runtime={})


def _plain(mapping: Mapping[str, Any], *keys: str) -> dict[str, Any]:
    """The named keys as JSON values."""
    return {k: v if isinstance(v, (str, int, float, bool, dict, list, type(None))) else str(v) for k in keys if k in mapping for v in [mapping[k]]}


def _context(context: object) -> Any:
    if isinstance(context, BaseModel):
        return context.model_dump(mode="json")
    if dataclasses.is_dataclass(context) and not isinstance(context, type):
        return dataclasses.asdict(context)
    if isinstance(context, Mapping):
        return {str(key): value for key, value in context.items()}
    return None


def _trace() -> dict[str, Any] | None:
    run = get_current_run_tree()
    if run is None:
        return None
    return {
        "trace_id": str(run.trace_id) if run.trace_id else None,
        "dotted_order": run.dotted_order,
        "session_name": run.session_name,
    }


class _Clients:
    """The SDK clients Blood asks for, one per url and headers."""

    def __init__(self) -> None:
        self._sync: dict[Any, Any] = {}
        self._async: dict[Any, Any] = {}

    @staticmethod
    def _make(factory: Callable[..., Any], cache: dict[Any, Any], params: dict[str, Any]) -> Any:
        if params["headers"] is None:
            return factory()
        key = (params["url"], frozenset(params["headers"].items()))
        if key not in cache:
            cache[key] = factory(url=params["url"], headers=params["headers"])
        return cache[key]

    @staticmethod
    def _method(client: Any, op: str) -> Callable[..., Any]:
        resource, name = op.split(".")
        return getattr(getattr(client, resource), name)

    @staticmethod
    def _answer(op: str, result: Any) -> Any:
        if op == "runs.cancel":
            return None
        if op in ("threads.search", "runs.list"):
            return [_record(op, found) for found in list(result)[:1]]
        return _record(op, result)

    def call(self, params: dict[str, Any], _next: Any) -> Any:
        client = self._make(get_sync_client, self._sync, params)
        return self._answer(params["op"], self._method(client, params["op"])(**params["args"]))

    async def acall(self, params: dict[str, Any], _next: Any) -> Any:
        client = self._make(get_client, self._async, params)
        pending = self._method(client, params["op"])(**params["args"])
        if params["budget_ms"] is not None:
            pending = asyncio.wait_for(pending, params["budget_ms"] / 1000)
        return self._answer(params["op"], await pending)


def _fork_history(state: Mapping[str, Any], plan: dict[str, Any]) -> list[dict[str, Any]]:
    """The parent's messages Blood's plan picks, then the task, as the SDK sends them."""
    history = list(state.get("messages", []))[: plan["to"]]
    if plan["summary"]:
        history = _DeepAgentsSummarizationMiddleware._apply_event_to_messages(history, state["_summarization_event"])
    history.append(HumanMessage(content=plan["task"]))
    history = deepcopy([m.model_copy(update={"artifact": None}) if isinstance(m, ToolMessage) else m for m in history])
    return history


def _json(value: Any) -> Any:
    return json.loads(json.dumps(value, default=lambda o: o.model_dump(mode="json") if isinstance(o, BaseModel) else str(o)))


def _record(op: str, result: Any) -> Any:
    """What the server answered, as JSON."""
    if isinstance(result, Mapping):
        return _json(dict(result))
    if op.startswith("runs."):
        return {"run_id": str(result["run_id"])}
    return None


def _serialized(messages: list[Any]) -> list[dict[str, Any]]:
    return [message.model_dump(mode="json", exclude={"artifact"}) for message in messages]


def _runtime(runtime: ToolRuntime, *, sync: bool) -> dict[str, Any]:
    state = runtime.state
    messages = state.get("messages") or []
    turn = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    config = runtime.config or {}
    event = state.get("_summarization_event")
    if isinstance(event, dict) and "summary_message" in event:
        event = {key: event.get(key) for key in ("cutoff_index", "cutoff_message_id")}
    else:
        event = None
    return {
        "tasks": state.get("async_tasks") or {},
        "forked": bool(state.get("_deepagents_forked_context")),
        "call_id": runtime.tool_call_id,
        "turn_calls": [{"id": c["id"], "name": c["name"], "args": c["args"]} for c in (turn.tool_calls if turn else [])],
        "ids": [getattr(m, "id", None) for m in messages],
        "calling": bool(messages and getattr(messages[-1], "tool_calls", None)),
        "event": event,
        "configurable": _plain(config.get("configurable") or {}, "thread_id", "assistant_id"),
        "metadata": _plain(config.get("metadata") or {}, "assistant_id"),
        "context": _context(runtime.context),
        "trace": _trace(),
        "sync": sync,
    }


def _reply(reply: dict[str, Any], runtime: ToolRuntime) -> str | Command:
    if "text" in reply:
        return reply["text"]
    message = ToolMessage(reply["content"], tool_call_id=runtime.tool_call_id)
    return Command(update={"messages": [message], "async_tasks": reply["tasks"]})


def _build_async_subagent_tools(agents: list[AsyncSubAgent]) -> list[StructuredTool]:
    specs = [dict(a) for a in agents]
    clients = _Clients()

    def sync_call(method: str, runtime: ToolRuntime, **params: Any) -> str | Command:
        host = _blood.Host({"agent_protocol": clients.call})
        host.operations["fork_messages"] = lambda plan, _next: _serialized(
            _hydrate_tool_messages(_fork_history(runtime.state, plan), runtime.state.get(_BLOB_PAYLOADS_KEY) or {})
        )
        sent = _runtime(runtime, sync=True)
        return _reply(_blood.call(_PREFIX + method, host=host, specs=specs, runtime=sent, **params), runtime)

    async def async_call(method: str, runtime: ToolRuntime, **params: Any) -> str | Command:
        async def fork(plan: dict[str, Any], _next: Any) -> list[dict[str, Any]]:
            payloads = runtime.state.get(_BLOB_PAYLOADS_KEY) or {}
            return _serialized(await _ahydrate_tool_messages(_fork_history(runtime.state, plan), payloads))

        host = _blood.Host({"agent_protocol": clients.acall, "fork_messages": fork})
        sent = _runtime(runtime, sync=False)
        return _reply(await _blood.acall(_PREFIX + method, host=host, specs=specs, runtime=sent, **params), runtime)

    def start_async_task(description: str, subagent_type: str, runtime: ToolRuntime) -> str | Command:
        return sync_call("start", runtime, description=description, subagent_type=subagent_type)

    async def astart_async_task(description: str, subagent_type: str, runtime: ToolRuntime) -> str | Command:
        return await async_call("start", runtime, description=description, subagent_type=subagent_type)

    def check_async_task(task_id: str, runtime: ToolRuntime) -> str | Command:
        return sync_call("check", runtime, task_id=task_id)

    async def acheck_async_task(task_id: str, runtime: ToolRuntime) -> str | Command:
        return await async_call("check", runtime, task_id=task_id)

    def update_async_task(task_id: str, message: str, runtime: ToolRuntime) -> str | Command:
        return sync_call("update", runtime, task_id=task_id, message=message)

    async def aupdate_async_task(task_id: str, message: str, runtime: ToolRuntime) -> str | Command:
        return await async_call("update", runtime, task_id=task_id, message=message)

    def cancel_async_task(task_id: str, runtime: ToolRuntime) -> str | Command:
        return sync_call("cancel", runtime, task_id=task_id)

    async def acancel_async_task(task_id: str, runtime: ToolRuntime) -> str | Command:
        return await async_call("cancel", runtime, task_id=task_id)

    def list_async_tasks(
        runtime: ToolRuntime,
        status_filter: Literal["running", "pending", "waiting", "success", "error", "cancelled", "all"] | None = None,
    ) -> str | Command:
        return sync_call("list", runtime, status_filter=status_filter)

    async def alist_async_tasks(
        runtime: ToolRuntime,
        status_filter: Literal["running", "pending", "waiting", "success", "error", "cancelled", "all"] | None = None,
    ) -> str | Command:
        return await async_call("list", runtime, status_filter=status_filter)

    built = [
        (start_async_task, astart_async_task, StartAsyncTaskSchema),
        (check_async_task, acheck_async_task, CheckAsyncTaskSchema),
        (update_async_task, aupdate_async_task, UpdateAsyncTaskSchema),
        (cancel_async_task, acancel_async_task, CancelAsyncTaskSchema),
        (list_async_tasks, alist_async_tasks, ListAsyncTasksSchema),
    ]
    described = _blood.call(_PREFIX + "tools", specs=specs)
    return [
        StructuredTool.from_function(name=name, func=func, coroutine=coroutine, description=description, infer_schema=False, args_schema=schema)
        for (name, description), (func, coroutine, schema) in zip(described, built, strict=True)
    ]


class AsyncSubAgentMiddleware(AgentMiddleware):
    """Middleware for async subagents running on remote Agent Protocol servers."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = AsyncSubAgentState

    def __init__(self, *, async_subagents: list[AsyncSubAgent], system_prompt: str | None = None) -> None:
        super().__init__()
        specs = [dict(a) for a in async_subagents]
        declared = _blood.call(_PREFIX + "declare", specs=specs, system_prompt=system_prompt)
        if declared["forked"]:
            warn_beta(name="forked subagents", obj_type="feature")
        self._specs = specs
        self._clients = _Clients()
        self.tools = _build_async_subagent_tools(async_subagents)
        self.system_prompt: str | None = declared["system_prompt"]

    def _hook_params(self, hook: str, state: Mapping[str, Any]) -> dict[str, Any]:
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        return {
            "hook": hook,
            "specs": self._specs,
            "tasks": state.get("async_tasks") or {},
            "last": None if last is None else {"content": last.content, "additional_kwargs": last.additional_kwargs},
            "calling": bool(getattr(last, "tool_calls", None)),
            "budget_ms": int(_PULL_TIMEOUT_SECONDS * 1000),
            "runtime": {},
        }

    @staticmethod
    def _update(reply: dict[str, Any] | None, state: Mapping[str, Any]) -> dict[str, Any] | None:
        if reply is None:
            return None
        update: dict[str, Any] = {}
        messages = []
        if "content" in reply:
            messages.append(state["messages"][-1].model_copy(update={"content": reply["content"]}))
        messages += reply.get("pulled", [])
        if messages:
            update["messages"] = messages
        if "tasks" in reply:
            update["async_tasks"] = reply["tasks"]
        if reply.get("jump"):
            update["jump_to"] = "model"
        return update

    def _hook(self, hook: str, state: Mapping[str, Any]) -> dict[str, Any] | None:
        host = _blood.Host({"agent_protocol": self._clients.call})
        return self._update(_blood.call(_PREFIX + "hook", host=host, **self._hook_params(hook, state))["update"], state)

    async def _ahook(self, hook: str, state: Mapping[str, Any]) -> dict[str, Any] | None:
        host = _blood.Host({"agent_protocol": self._clients.acall})
        reply = await _blood.acall(_PREFIX + "hook", host=host, **self._hook_params(hook, state))
        return self._update(reply["update"], state)

    def before_agent(self, state: AsyncSubAgentState, runtime: Any) -> dict[str, Any] | None:
        return self._hook("before_agent", state)

    async def abefore_agent(self, state: AsyncSubAgentState, runtime: Any) -> dict[str, Any] | None:
        return await self._ahook("abefore_agent", state)

    def before_model(self, state: AsyncSubAgentState, runtime: Any) -> dict[str, Any] | None:
        return None

    async def abefore_model(self, state: AsyncSubAgentState, runtime: Any) -> dict[str, Any] | None:
        return await self._ahook("abefore_model", state)

    def after_model(self, state: AsyncSubAgentState, runtime: Any) -> dict[str, Any] | None:
        return None

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state: AsyncSubAgentState, runtime: Any) -> dict[str, Any] | None:
        return await self._ahook("aafter_model", state)

    @_blood.leaves_conversation
    def _with_prompt(self, request: ModelRequest) -> ModelRequest:
        if self.system_prompt is None:
            return request
        return request.override(system_message=append_to_system_message(request.system_message, self.system_prompt))

    @_blood.leaves_conversation
    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        return handler(self._with_prompt(request))

    @_blood.leaves_conversation
    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        return await handler(self._with_prompt(request))
