"""`deepagents.middleware.subagents`, answered by Blood. Declarations and marshalling only; see `_agent.py`."""

from __future__ import annotations

import contextlib
import dataclasses
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated, Any, NotRequired, TypedDict

from langchain.agents import AgentState
from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse, OmitFromSchema, TracePolicy, omit_payload
from langchain.tools import BaseTool, ToolRuntime
from langchain_core._api.beta_decorator import warn_beta
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import Runnable, RunnableBinding
from langchain_core.tools import StructuredTool
from langgraph.pregel import Pregel
from langgraph.types import Command
from langsmith.run_helpers import get_tracing_context, tracing_context
from pydantic import BaseModel, Field, ValidationError, model_validator

from deepagents import _blood, _stubs
from deepagents.middleware.summarization import SUMMARIZATION_EVENT_KEY, SUMMARIZATION_SESSION_ID_KEY, _DeepAgentsSummarizationMiddleware  # noqa: F401

SUBAGENT_RESPONSE_FORMAT_CONFIG_KEY = "__deepagents_subagent_response_format"
_FORK_INSTRUCTIONS_KEY = "_deepagents_fork_instructions"
_DEEP_STACK_KEY = "_deepagents_deep_stack"
_SKILLS_KEY = "_deepagents_skills"
_RULES_KEY = "_deepagents_rules"
_OWN_KEY = "_deepagents_own_middleware"

__getattr__ = _stubs.attribute(
    __name__,
    {
        "TASK_TOOL_DESCRIPTION": "middleware.subagents.task_tool_description",
        "DEFAULT_GENERAL_PURPOSE_DESCRIPTION": "middleware.subagents.general_purpose_description",
        "GENERAL_PURPOSE_SUBAGENT": "middleware.subagents.general_purpose",
        "DEFAULT_SUBAGENT_PROMPT": "middleware.subagents.default_prompt",
        "_FORK_RECURSION_REFUSAL": "middleware.subagents.fork_recursion_refusal",
        "_FORK_TASK_PREAMBLE": "middleware.subagents.fork_task_preamble",
        "_FORKED_CONTEXT_KEY": "middleware.subagents.forked_context_key",
    },
)


class SubAgent(TypedDict):
    """Specification for a declarative subagent."""

    name: str
    description: str
    tools: NotRequired[Sequence[BaseTool | Callable | dict[str, Any]]]
    model: NotRequired[Any]
    middleware: NotRequired[list[AgentMiddleware]]
    interrupt_on: NotRequired[dict[str, Any]]
    skills: NotRequired[list[str]]
    permissions: NotRequired[list[Any]]
    response_format: NotRequired[Any]
    system_prompt: NotRequired[str]
    mode: NotRequired[str]


class CompiledSubAgent(TypedDict):
    """A pre-compiled agent spec."""

    name: str
    description: str
    runnable: Runnable
    mode: NotRequired[str]


def _summary(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": spec["name"],
        "description": spec.get("description", ""),
        "mode": spec.get("mode"),
        "compiled": "runnable" in spec,
        "skills": bool(spec.get("skills")),
        "instructions": spec.get(_FORK_INSTRUCTIONS_KEY),
    }


def _forked(spec: dict[str, Any], *, compiled: bool) -> bool:
    return _blood.call("middleware.subagents.forked", spec=_summary(spec), compiled=compiled)


def _is_forked_subagent(spec: dict[str, Any]) -> bool:
    return _forked(spec, compiled=False)


def _is_forked_compiled_subagent(spec: dict[str, Any]) -> bool:
    return _forked(spec, compiled=True)


class TaskToolSchema(BaseModel):
    """Input schema for the `task` tool."""

    description: str = Field(
        description=(
            "A detailed description of the task for the subagent to perform autonomously. "
            "Include all necessary context and specify the expected output format."
        )
    )

    subagent_type: str = Field(description=("The type of subagent to use. Must be one of the available agent types listed in the tool description."))

    @model_validator(mode="before")
    @classmethod
    def _reject_unknown_keys(cls, data: object) -> object:
        if isinstance(data, dict):
            arguments = {str(key): value for key, value in data.items()}
            unknown = _blood.call("middleware.subagents.unknown_args", keys=list(arguments))
            if unknown:
                errors = [
                    {"type": "value_error", "loc": (key,), "input": arguments[key], "ctx": {"error": ValueError(message)}}
                    for key, message in unknown
                ]
                raise ValidationError.from_exception_data(cls.__name__, errors)
        return data


class _ForkedContextState(AgentState):
    _deepagents_forked_context: NotRequired[Annotated[bool, OmitFromSchema(input=False, output=True)]]


class _ForkTaskToolMiddleware(AgentMiddleware):
    """Gives a forked subagent the real `task` tool, guarded against recursion."""

    state_schema = _ForkedContextState

    def __init__(self, task_tool: BaseTool) -> None:
        self.tools = [task_tool]


@contextlib.contextmanager
def _subagent_tracing_context():
    current = get_tracing_context()
    merged = {**(current.get("metadata") or {}), "ls_agent_type": "subagent"}
    with tracing_context(**{**current, "metadata": merged}):
        yield


def _own_middleware(spec: dict[str, Any]) -> list[AgentMiddleware]:
    """A spec's middleware as Blood is given it; a deep agent lists the assembled stack under `middleware`."""
    return spec.get(_OWN_KEY, spec.get("middleware", []))


def create_sub_agent(spec: SubAgent, *, state_schema: type | None = None, response_format: Any = None) -> Any:
    """Create a runnable agent from a raw `SubAgent` spec, on Blood's runtime."""
    import deepagents._agent as _agent

    wire, agent, spec = _assemble("graph.create_sub_agent", spec, state_schema, response_format)
    rules = spec.get(_RULES_KEY) or []
    from deepagents.middleware import filesystem

    base = state_schema if state_schema is not None else AgentState
    schemas = (base, *(m.state_schema for m in _own_middleware(spec)))
    return _agent.Agent(wire, agent, None, None, video=filesystem.video_dependencies_available(), rules=rules, schemas=schemas)


def _assemble(method: str, spec: dict[str, Any], state_schema: type | None, response_format: Any = None) -> tuple[Any, Any, dict[str, Any]]:
    """What Blood answers `method` for a declarative spec, the wire holding its objects, and the spec as resolved."""
    import deepagents._agent as _agent

    if "tools" in spec and isinstance(spec.get("model"), str):
        from deepagents._models import resolve_model

        spec = {**spec, "model": resolve_model(spec["model"])}
    wire = _agent.Wire(_blood.Host())
    stack = spec.get(_DEEP_STACK_KEY)
    profiled = {}
    if isinstance(stack, dict):
        from deepagents.graph import _harness, _middleware_class

        profiled = {
            "harness": _harness(wire, stack["profile"], stack["extra"]),
            "main": stack["main"],
            "general": stack["general"],
            "memory": stack["memory"],
            "middleware_classes": [_middleware_class(m) for m in _own_middleware(spec)],
        }
    from deepagents.middleware import filesystem

    rules = spec.get(_RULES_KEY) or []
    video = filesystem.video_dependencies_available()
    agent = _blood.call(
        method,
        host=wire.host,
        name=spec["name"],
        has_model="model" in spec,
        model=wire.host.keep(spec.get("model")),
        model_facts=wire.model_facts(spec.get("model")),
        has_tools="tools" in spec,
        tools=[wire.tool(t) for t in spec.get("tools") or []],
        system_prompt=wire.dump(prompt) if isinstance(prompt := spec.get("system_prompt"), SystemMessage) else prompt,
        middleware=[wire.middleware(m) for m in _own_middleware(spec)],
        channels=wire.channels(state_schema if state_schema is not None else AgentState),
        interrupt_on=wire.encode(spec.get("interrupt_on")),
        response_format=wire.response_format(response_format if response_format is not None else spec.get("response_format")),
        deep=bool(stack),
        video=video,
        rules=[vars(rule) for rule in rules],
        skills=spec.get(_SKILLS_KEY),
        **profiled,
    )
    return wire, agent, spec


_STREAM_MODES = ["values", "checkpoints"]


def _compiled_graph(runnable: Any) -> Pregel | None:
    graph = runnable.bound if isinstance(runnable, RunnableBinding) else runnable
    return graph if isinstance(graph, Pregel) else None


def _run_subagent(runnable: Any, state: dict, config: dict, *, fallback_ns: str | None) -> tuple[Any, str | None]:
    graph = _compiled_graph(runnable)
    if graph is None:
        return runnable.invoke(state, config), fallback_ns
    result, checkpoint_ns = None, None
    for mode, chunk in runnable.stream(state, config, stream_mode=_STREAM_MODES, output_keys=graph.output_channels):
        if mode == "values":
            result = chunk
        elif checkpoint_ns is None:
            checkpoint_ns = chunk["config"]["configurable"]["checkpoint_ns"]
    return result, checkpoint_ns


async def _arun_subagent(runnable: Any, state: dict, config: dict, *, fallback_ns: str | None) -> tuple[Any, str | None]:
    graph = _compiled_graph(runnable)
    if graph is None:
        return await runnable.ainvoke(state, config), fallback_ns
    result, checkpoint_ns = None, None
    async for mode, chunk in runnable.astream(state, config, stream_mode=_STREAM_MODES, output_keys=graph.output_channels):
        if mode == "values":
            result = chunk
        elif checkpoint_ns is None:
            checkpoint_ns = chunk["config"]["configurable"]["checkpoint_ns"]
    return result, checkpoint_ns


def _unchanged(key: str, value: object, inputs: dict) -> bool:
    return key in inputs and (value is inputs[key] or (value == inputs[key]) is True)


def _structured(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "model_dump_json"):
        return value.model_dump_json()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return json.dumps(dataclasses.asdict(value))
    return json.dumps(value)


def _refusal_block(message: object) -> Any:
    if not isinstance(message, BaseMessage):
        return None
    return next((block for block in message.content_blocks if block["type"] == "refusal"), None)


class _Call:
    """One `task` call: the Python objects Blood names while it decides."""

    def __init__(self, specs, runnables, variant, runtime: ToolRuntime) -> None:
        import deepagents._agent as _agent

        self.specs = specs
        self.runnables = runnables
        self.variant = variant
        self.runtime = runtime
        self.wire = _agent.Wire(_blood.Host())
        self.inputs: dict[str, Any] = {}
        self.result: Any = None

    def params(self, description: str, subagent_type: str, private_keys: frozenset[str]) -> dict[str, Any]:
        state = self.runtime.state
        messages = state.get("messages", [])
        event = state.get("_summarization_event")
        if isinstance(event, dict) and "summary_message" in event:
            event = {key: event.get(key) for key in ("cutoff_index", "cutoff_message_id")}
        else:
            event = None
        config = self.runtime.config
        configurable = (config.get("configurable") if isinstance(config, dict) else None) or {}
        forked = state.get("_deepagents_forked_context")
        return {
            "specs": [_summary(s) for s in self.specs],
            "subagent_type": subagent_type,
            "description": description,
            "call_id": self.runtime.tool_call_id,
            "forked_state": bool(forked),
            "response_format": None if configurable.get(SUBAGENT_RESPONSE_FORMAT_CONFIG_KEY) is None else True,
            "private_keys": sorted(private_keys),
            "state_keys": list(state),
            "ids": [getattr(m, "id", None) for m in messages],
            "calling": bool(messages and getattr(messages[-1], "tool_calls", None)),
            "event": event,
        }

    def prepare(self, params: dict[str, Any]) -> tuple[Any, dict, dict, str | None]:
        state = self.runtime.state
        inputs = {key: state[key] for key in params["keys"]}
        if params["mark"]:
            inputs[params["mark"]] = True
        history = list(state.get("messages", []))[: params["to"]]
        if params["summary"]:
            history = _DeepAgentsSummarizationMiddleware._apply_event_to_messages(history, state["_summarization_event"])
        inputs["messages"] = [*history, HumanMessage(content=params["task"])]
        self.inputs = inputs
        runnable = self.variant(params["index"]) if params["variant"] else self.runnables[params["index"]]
        config = params["config"]
        fallback = (self.runtime.config.get("configurable") or {}).get("checkpoint_ns")
        return runnable, inputs, config, fallback

    def describe(self, result: Any, checkpoint_ns: str | None) -> dict[str, Any]:
        self.result = result
        if "messages" not in result:
            return {"has_messages": False}
        messages = result["messages"]
        structured = _structured(result.get("structured_response"))
        return {
            "has_messages": True,
            "keys": list(result),
            "unchanged": [k for k, v in result.items() if _unchanged(k, v, self.inputs)],
            "structured": structured,
            "messages": [self.wire.dump(m) for m in messages if isinstance(m, BaseMessage)],
            "refusal": _refusal_block(messages[-1] if messages else None),
            "checkpoint_ns": checkpoint_ns,
        }

    def run(self, params: dict[str, Any], _next: Any) -> dict[str, Any]:
        runnable, inputs, config, fallback = self.prepare(params)
        with _subagent_tracing_context():
            return self.describe(*_run_subagent(runnable, inputs, config, fallback_ns=fallback))

    async def arun(self, params: dict[str, Any], _next: Any) -> dict[str, Any]:
        runnable, inputs, config, fallback = self.prepare(params)
        with _subagent_tracing_context():
            return self.describe(*await _arun_subagent(runnable, inputs, config, fallback_ns=fallback))

    def refusal(self, params: dict[str, Any], _next: Any) -> Any:
        error = self.wire.host.kept(params["cause"])
        return _refusal_block(getattr(error, "raw_message", None) or getattr(error, "ai_message", None))

    def host(self, run: Callable[..., Any]) -> _blood.Host:
        self.wire.host.operations = {"subagent.run": run, "subagent.refusal": self.refusal}
        return self.wire.host

    def answer(self, reply: dict[str, Any]) -> str | Command:
        if "text" in reply:
            return reply["text"]
        message = ToolMessage(reply["content"], tool_call_id=self.runtime.tool_call_id, artifact=reply["artifact"])
        return Command(update={**{k: self.result[k] for k in reply["keys"]}, "messages": [message]})


def _build_task_tool(
    subagents: Sequence[Any],
    task_description: str | None = None,
    *,
    private_state_keys: frozenset[str] = frozenset(),
    state_schema: type | None = None,
) -> BaseTool:
    declared = _blood.call(
        "middleware.subagents.declare",
        specs=[_summary(s) for s in subagents],
        task_description=task_description,
        system_prompt=None,
    )
    description = declared["description"]

    def make_tool() -> BaseTool:
        return StructuredTool.from_function(
            name="task", func=task, coroutine=atask, description=description, infer_schema=False, args_schema=TaskToolSchema
        )

    def resolved(spec: dict[str, Any]) -> dict[str, Any]:
        if not _is_forked_subagent(spec):
            return spec
        middleware = list(_own_middleware(spec))
        at = _blood.call("middleware.subagents.fork_position", names=[m.name for m in middleware])
        middleware.insert(at, _ForkTaskToolMiddleware(make_tool()))
        return {**{k: v for k, v in spec.items() if k not in ("mode", _OWN_KEY)}, "middleware": middleware}

    def compile_spec(spec: dict[str, Any], config: dict[str, Any] | None, response_format: Any = None) -> Any:
        if config is not None:
            return spec["runnable"].with_config(config)
        return create_sub_agent(resolved(spec), state_schema=state_schema, response_format=response_format)

    def call_for(runtime: ToolRuntime, runnables: list[Any]) -> _Call:
        def variant(index: int) -> Any:
            response_format = runtime.config["configurable"][SUBAGENT_RESPONSE_FORMAT_CONFIG_KEY]
            return compile_spec(subagents[index], declared["configs"][index], response_format)

        return _Call(subagents, runnables, variant, runtime)

    def task(description: str, subagent_type: str, runtime: ToolRuntime) -> str | Command:
        call = call_for(runtime, list(graphs.values()))
        params = call.params(description, subagent_type, private_state_keys)
        return call.answer(_blood.call("middleware.subagents.task", host=call.host(call.run), **params))

    async def atask(description: str, subagent_type: str, runtime: ToolRuntime) -> str | Command:
        call = call_for(runtime, list(graphs.values()))
        params = call.params(description, subagent_type, private_state_keys)
        return call.answer(await _blood.acall("middleware.subagents.task", host=call.host(call.arun), **params))

    graphs = {spec["name"]: compile_spec(spec, config) for spec, config in zip(subagents, declared["configs"], strict=True)}
    return make_tool()


class SubAgentMiddleware(AgentMiddleware):
    """Middleware for providing subagents to an agent via a `task` tool."""

    trace_policy = TracePolicy(process_inputs=omit_payload)

    def __init__(
        self,
        *,
        backend: Any,
        subagents: Sequence[SubAgent | CompiledSubAgent],
        system_prompt: str | None = None,
        task_description: str | None = None,
        private_state_keys: frozenset[str] | None = None,
        state_schema: type | None = None,
    ) -> None:
        super().__init__()
        declared = _blood.call(
            "middleware.subagents.declare",
            specs=[_summary(s) for s in subagents],
            task_description=task_description,
            system_prompt=system_prompt,
        )
        self._backend = backend
        self._subagents = subagents
        self._private_state_keys = private_state_keys or frozenset()
        self._task_description = task_description
        self._state_schema = state_schema
        if declared["forked"]:
            warn_beta(name="forked subagents", obj_type="feature")
        self.subagent_names: frozenset[str] = frozenset(spec["name"] for spec in subagents)
        self.system_prompt = declared["system_prompt"]
        self.private_state_keys = self._private_state_keys

    @property
    def private_state_keys(self) -> frozenset[str]:
        """State keys stripped from parent state before invoking subagents."""
        return self._private_state_keys

    @private_state_keys.setter
    def private_state_keys(self, value: frozenset[str]) -> None:
        self._private_state_keys = value
        self.tools = [
            _build_task_tool(self._subagents, self._task_description, private_state_keys=value, state_schema=self._state_schema)
        ]

    @_blood.leaves_conversation
    def _with_prompt(self, request: ModelRequest) -> ModelRequest:
        if self.system_prompt is None:
            return request
        message = request.system_message
        blocks = _blood.call(
            "middleware.subagents.append_prompt",
            blocks=list(message.content_blocks) if message else [],
            text=self.system_prompt,
        )
        return request.override(system_message=SystemMessage(content_blocks=blocks))

    @_blood.leaves_conversation
    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        return handler(self._with_prompt(request))

    @_blood.leaves_conversation
    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        return await handler(self._with_prompt(request))
