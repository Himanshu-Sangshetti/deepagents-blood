"""`deepagents.middleware.rubric`, answered by Blood.

The grader sub-agent is LangChain's own `create_agent`: Blood's agent has no structured output yet.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from importlib import import_module
from typing import Annotated, Any, Literal, NotRequired

from langchain.agents import create_agent
from langchain.agents.middleware.types import AgentMiddleware, AgentState, PrivateStateAttr, TracePolicy, hook_config, omit_payload
from langchain.agents.structured_output import MultipleStructuredOutputsError, StructuredOutputValidationError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage, add_notification_metadata
from langchain_core.runnables import RunnableConfig, ensure_config
from langgraph.errors import GraphBubbleUp
from langsmith.run_helpers import get_current_run_tree
from pydantic import BaseModel, Discriminator, Field, model_validator
from typing_extensions import TypedDict

import deepagents._models
from deepagents import _blood

logger = logging.getLogger(__name__)

_CONSTANTS: dict[str, str] = _blood.call("middleware.rubric.constants")
RUBRIC_GRADER_MESSAGE_SOURCE: str = _CONSTANTS["RUBRIC_GRADER_MESSAGE_SOURCE"]
GRADER_SYSTEM_PROMPT: str = _CONSTANTS["GRADER_SYSTEM_PROMPT"]
_RUBRIC_KEY = "rubric"
_STATE_KEYS: list[str] = _CONSTANTS["STATE_KEYS"]

GraderVerdict = Literal["satisfied", "needs_revision", "failed"]
RubricResult = GraderVerdict | Literal["max_iterations_reached", "grader_error"]


class CriterionPass(TypedDict):
    """Per-criterion grader verdict when the criterion passes."""

    name: str
    passed: Literal[True]


class CriterionFail(TypedDict):
    """Per-criterion grader verdict when the criterion fails."""

    name: str
    passed: Literal[False]
    gap: str


CriterionEval = Annotated[CriterionPass | CriterionFail, Discriminator("passed")]


class RubricEvaluation(TypedDict):
    """One grader evaluation."""

    grading_run_id: str
    iteration: int
    result: RubricResult
    explanation: str
    criteria: list[CriterionEval]
    unverified: bool


class RubricState(AgentState):
    """State schema for `RubricMiddleware`."""

    rubric: NotRequired[str]
    _rubric_status: NotRequired[Annotated[RubricResult | None, PrivateStateAttr]]
    _rubric_iterations: NotRequired[Annotated[int, PrivateStateAttr]]
    _rubric_evaluations: NotRequired[Annotated[list[RubricEvaluation], PrivateStateAttr]]
    _current_grading_run_id: NotRequired[Annotated[str, PrivateStateAttr]]
    _active_rubric: NotRequired[Annotated[str, PrivateStateAttr]]
    _rubric_criteria: NotRequired[Annotated[list[str], PrivateStateAttr]]


class GraderResponse(BaseModel):
    """Structured output the grader sub-agent must emit.

    Passed as `response_format=GraderResponse` to `create_agent` so the
    underlying provider's structured output strategy is auto-selected.
    """

    result: GraderVerdict
    explanation: str
    criteria: list[CriterionEval]

    @model_validator(mode="after")
    def _check_result_consistency(self) -> GraderResponse:
        answer = _ask("check_verdict", result=self.result, passed=[c["passed"] for c in self.criteria])
        if not answer["consistent"]:
            raise ValueError
        return self

    @classmethod
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
        return _ask("grader_schema", schema=super().model_json_schema(*args, **kwargs))


def _ask(method: str, host: _blood.Host | None = None, **params: Any) -> Any:  # noqa: ANN401
    return _blood.call(f"middleware.rubric.{method}", host=host, **params)


def _json_safe(value: Any) -> Any:  # noqa: ANN401
    return json.loads(_blood._well_formed(json.dumps(value, default=repr, ensure_ascii=False)))  # noqa: SLF001


def _state_values(state: Mapping[str, Any]) -> dict[str, Any]:
    return {key: state[key] for key in _STATE_KEYS if key in state}


def _verdict(graded: GraderResponse) -> dict[str, Any]:
    return {"result": graded.result, "explanation": graded.explanation, "criteria": [dict(c) for c in graded.criteria]}


class _Sink:
    """The operations Blood calls back into: the stream writer, the `on_evaluation` callback and the log."""

    def __init__(
        self,
        runtime: Any = None,  # noqa: ANN401
        callback: Any = None,  # noqa: ANN401
        error: BaseException | None = None,
    ) -> None:
        self.runtime = runtime
        self.callback = callback
        self.error = error
        self.host = _blood.Host({"rubric.emit": self.emit, "rubric.evaluated": self.evaluated, "rubric.log": self.log})

    def emit(self, event: dict[str, Any], _next: Any) -> None:  # noqa: ANN401
        writer = getattr(self.runtime, "stream_writer", None)
        if writer is not None:
            writer(event)

    def evaluated(self, evaluation: dict[str, Any], _next: Any) -> dict[str, Any]:  # noqa: ANN401
        if self.callback is not None:
            try:
                self.callback(evaluation)
            except Exception as error:
                self.error = error
                raise
        return evaluation

    def log(self, record: dict[str, Any], _next: Any) -> None:  # noqa: ANN401
        level = logging.getLevelName(record["level"].upper())
        logger.log(level, "%s", record["message"], exc_info=self.error if record["trace"] else None)


def _update(update: dict[str, Any]) -> dict[str, Any]:
    text = update.pop("revision", None)
    if text is not None:
        message = HumanMessage(content=text, name=RUBRIC_GRADER_MESSAGE_SOURCE)
        update["messages"] = [add_notification_metadata(message, source=RUBRIC_GRADER_MESSAGE_SOURCE)]
    return update


def _identifiers(model: object) -> list[str]:
    values = (getattr(model, attr, None) for attr in ("model_name", "model", "model_id"))
    return [value if isinstance(value, str) else "" for value in values]


def _configured_model_label(model: str | BaseChatModel) -> str:
    if isinstance(model, str):
        return model
    return _ask("model_label", class_name=type(model).__name__, attrs=_identifiers(model))


def _tool_names(message: AIMessage) -> list[Any]:
    return [call.get("name") for call in message.tool_calls]


def _strategy_from_result(result: dict[str, Any]) -> str | None:
    messages = result.get("messages")
    final = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None) if isinstance(messages, list) else None
    return _ask(
        "strategy_from_result",
        has_response=result.get("structured_response") is not None,
        names=None if final is None else _tool_names(final),
    )


def _strategy_from_exception(exc: BaseException) -> str | None:
    found: list[BaseException] = [exc]
    numbers = {id(exc): 0}

    def number(error: BaseException | None) -> int | None:
        if error is None:
            return None
        if id(error) not in numbers:
            numbers[id(error)] = len(found)
            found.append(error)
        return numbers[id(error)]

    nodes: list[dict[str, Any]] = []
    while len(nodes) < len(found):
        current = found[len(nodes)]
        nodes.append(
            {
                "multiple": isinstance(current, MultipleStructuredOutputsError),
                "validation_tools": _tool_names(current.ai_message) if isinstance(current, StructuredOutputValidationError) else None,
                "group": [number(e) for e in current.exceptions] if isinstance(current, BaseExceptionGroup) else [],
                "cause": number(current.__cause__),
                "context": number(current.__context__),
            }
        )
    return _ask("strategy_from_exception", nodes=nodes)


def _fallback_patterns() -> dict[str, Any]:
    try:
        factory = import_module("langchain.agents.factory")
    except ImportError:
        return {"kind": "unimportable"}
    patterns = getattr(factory, "FALLBACK_MODELS_WITH_STRUCTURED_OUTPUT", None)
    if patterns is None:
        return {"kind": "missing"}
    if isinstance(patterns, str) or not isinstance(patterns, Sequence):
        return {"kind": "unsupported", "type_name": type(patterns).__name__}
    if not all(isinstance(pattern, str) for pattern in patterns):
        return {"kind": "mixed"}
    return {"kind": "sequence", "items": list(patterns)}


class RubricMiddleware(AgentMiddleware[RubricState, Any, Any]):
    """Middleware that drives self-evaluated iteration against a rubric."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = RubricState

    def __init__(
        self,
        *,
        model: str | BaseChatModel,
        system_prompt: str | None = None,
        tools: Sequence[Any] | None = None,
        grader_middleware: Sequence[AgentMiddleware[Any, Any, Any]] | None = None,
        grader_context_schema: type[Any] | None = None,
        grader_state_schema: type[AgentState[Any]] | None = None,
        prepare_messages_for_grader: Any = None,  # noqa: ANN401
        build_grader_state: Any = None,  # noqa: ANN401
        max_iterations: int = 3,
        on_evaluation: Any = None,  # noqa: ANN401
    ) -> None:
        is_int = isinstance(max_iterations, int) and not isinstance(max_iterations, bool)
        callbacks = {"prepare_messages_for_grader": prepare_messages_for_grader, "build_grader_state": build_grader_state}
        config = _ask(
            "configure",
            own_prompt=bool(system_prompt),
            own_tools=bool(tools),
            has_model=bool(model),
            is_int=is_int,
            type_name=type(max_iterations).__name__,
            max_iterations=max_iterations if is_int else None,
            has_schema=grader_state_schema is not None,
            has_build=build_grader_state is not None,
            not_callable=[name for name, callback in callbacks.items() if callback is not None and not callable(callback)],
        )
        self.max_iterations = config["max_iterations"]
        self._model = model
        self._model_label = _configured_model_label(model)
        self._system_prompt = system_prompt if config["system_prompt"] == "caller" else GRADER_SYSTEM_PROMPT
        self._tools = list(tools) if config["tools"] == "caller" else []
        self._grader_middleware = grader_middleware or ()
        self._grader_context_schema = grader_context_schema
        self._grader_state_schema = grader_state_schema
        self._prepare_messages_for_grader = prepare_messages_for_grader
        self._build_grader_state = build_grader_state
        self._on_evaluation = on_evaluation
        self._grader: Any = None
        self._resolved_model: BaseChatModel | None = None

    def before_agent(self, state: RubricState, runtime: Any) -> dict[str, Any] | None:  # noqa: ANN401, ARG002
        return _ask("before_agent", state=_state_values(state))["update"]

    async def abefore_agent(self, state: RubricState, runtime: Any) -> dict[str, Any] | None:  # noqa: ANN401
        return self.before_agent(state, runtime)

    @hook_config(can_jump_to=["model"])
    def after_agent(self, state: RubricState, runtime: Any) -> dict[str, Any] | None:  # noqa: ANN401
        prep = self._prepare_evaluation(state, runtime)
        if prep is None:
            return None
        grading_run_id, iteration = prep
        try:
            graded = self._grade(state, iteration, context=getattr(runtime, "context", None))
        except GraphBubbleUp:
            raise
        except Exception as exc:  # noqa: BLE001
            return self._handle_grader_exception(runtime, state, grading_run_id, iteration, exc)
        return self._finalize_evaluation(graded, state, runtime, grading_run_id, iteration)

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state: RubricState, runtime: Any) -> dict[str, Any] | None:  # noqa: ANN401
        prep = self._prepare_evaluation(state, runtime)
        if prep is None:
            return None
        grading_run_id, iteration = prep
        try:
            graded = await self._agrade(state, iteration, context=getattr(runtime, "context", None))
        except GraphBubbleUp:
            raise
        except Exception as exc:  # noqa: BLE001
            return self._handle_grader_exception(runtime, state, grading_run_id, iteration, exc)
        return self._finalize_evaluation(graded, state, runtime, grading_run_id, iteration)

    def _prepare_evaluation(self, state: RubricState, runtime: Any) -> tuple[str, int] | None:  # noqa: ANN401
        prep = _ask("prepare", _Sink(runtime).host, state=_state_values(state))
        return None if prep is None else (prep["grading_run_id"], prep["iteration"])

    def _finalize_evaluation(
        self,
        graded: GraderResponse,
        state: RubricState,
        runtime: Any,  # noqa: ANN401
        grading_run_id: str,
        iteration: int,
    ) -> dict[str, Any]:
        sink = _Sink(runtime, self._on_evaluation)
        return _update(
            _ask(
                "finalize",
                sink.host,
                state=_state_values(state),
                graded=_verdict(graded),
                max_iterations=self.max_iterations,
                grading_run_id=grading_run_id,
                iteration=iteration,
            )
        )

    def _handle_grader_exception(
        self,
        runtime: Any,  # noqa: ANN401
        state: RubricState,
        grading_run_id: str,
        iteration: int,
        exc: Exception,
    ) -> dict[str, Any]:
        metadata = self._grader_trace_metadata(effective_strategy=_strategy_from_exception(exc))
        self._record_grader_trace_metadata(metadata)
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and not isinstance(status, bool):
            status = int(status)
        else:
            status = None
        return _ask(
            "failure",
            _Sink(runtime, self._on_evaluation, exc).host,
            state=_state_values(state),
            failure={"type": type(exc).__name__, "message": _blood._well_formed(str(exc)), "status_code": status},  # noqa: SLF001
            label=metadata["rubric_grader_configured_model"],
            strategy=metadata["rubric_grader_effective_strategy"],
            grading_run_id=grading_run_id,
            iteration=iteration,
        )

    def _ensure_grader(self) -> Any:  # noqa: ANN401
        if self._grader is not None:
            return self._grader
        # `resolve_model` is not ported; upstream's returns a model object unchanged, so only a name needs it.
        resolved = self._model
        spec = _ask("grader_spec", is_model=isinstance(resolved, BaseChatModel))
        if spec["resolve_model"]:
            resolved = deepagents._models.resolve_model(resolved)
        self._resolved_model = resolved
        available = {
            "model": resolved,
            "system_prompt": self._system_prompt,
            "tools": self._tools,
            "middleware": self._grader_middleware,
            "response_format": GraderResponse,
            "state_schema": self._grader_state_schema,
            "context_schema": self._grader_context_schema,
        }
        self._grader = create_agent(name=spec["name"], **{argument: available[argument] for argument in spec["arguments"]})
        return self._grader

    def _grader_trace_metadata(self, *, effective_strategy: str | None = None) -> dict[str, str]:
        model = self._resolved_model or self._model
        facts = None
        patterns = None
        if effective_strategy is None:
            profile = getattr(model, "profile", None)
            facts = {
                "is_str": isinstance(model, str),
                "attrs": _identifiers(model),
                "profile_structured_output": bool(isinstance(profile, Mapping) and profile.get("structured_output")),
                "has_tools": bool(self._tools),
            }
            patterns = _fallback_patterns()
        return _ask(
            "trace_metadata",
            _Sink().host,
            label=self._model_label,
            effective_strategy=effective_strategy,
            facts=facts,
            patterns=patterns,
        )

    @staticmethod
    def _grader_invocation_config(metadata: dict[str, str]) -> RunnableConfig:
        inherited = ensure_config().get("metadata") or {}
        return {"metadata": {**inherited, **metadata}}

    @staticmethod
    def _record_grader_trace_metadata(metadata: dict[str, str]) -> None:
        try:
            run = get_current_run_tree()
            if run is not None:
                run.add_metadata(metadata)
        except Exception:  # noqa: BLE001
            logger.debug("Could not attach rubric grader metadata to the current trace", exc_info=True)

    @staticmethod
    def _usability_correction(state: RubricState, graded: GraderResponse) -> str | None:
        return _ask("correction", state=_state_values(state), graded=_verdict(graded))["correction"]

    def _grade(self, state: RubricState, iteration: int, *, context: object | None = None) -> GraderResponse:
        sink = _Sink()
        answers: list[GraderResponse] = []

        def invoke(params: dict[str, Any], _next: Any) -> dict[str, Any]:  # noqa: ANN401
            correction = params["correction"]
            try:
                if correction is None:
                    graded = self._invoke_grader(state, iteration, context=context)
                else:
                    graded = self._invoke_grader(state, iteration, correction, context=context)
            except Exception as error:
                sink.error = error
                raise
            answers.append(graded)
            return {**_verdict(graded), "answer": len(answers) - 1}

        sink.host.operations["rubric.invoke"] = invoke
        chosen = _ask("grade", sink.host, state=_state_values(state), iteration=iteration)
        return answers[chosen["answer"]]

    async def _agrade(self, state: RubricState, iteration: int, *, context: object | None = None) -> GraderResponse:
        sink = _Sink()
        answers: list[GraderResponse] = []

        async def invoke(params: dict[str, Any], _next: Any) -> dict[str, Any]:  # noqa: ANN401
            correction = params["correction"]
            try:
                if correction is None:
                    graded = await self._ainvoke_grader(state, iteration, context=context)
                else:
                    graded = await self._ainvoke_grader(state, iteration, correction, context=context)
            except Exception as error:
                sink.error = error
                raise
            answers.append(graded)
            return {**_verdict(graded), "answer": len(answers) - 1}

        sink.host.operations["rubric.invoke"] = invoke
        chosen = await _blood.acall("middleware.rubric.grade", host=sink.host, state=_state_values(state), iteration=iteration)
        return answers[chosen["answer"]]

    def _grader_input(self, state: RubricState, iteration: int, correction: str | None = None) -> dict[str, Any]:
        grader_state = state
        if self._prepare_messages_for_grader:
            grader_state = RubricState(**state)
            grader_state["messages"] = self._prepare_messages_for_grader(list(state.get("messages", [])))
        payload = self._build_grader_payload(grader_state, iteration, correction)
        grader_input = dict(self._build_grader_state(grader_state, iteration)) if self._build_grader_state else {}
        _ask("check_grader_state", keys=[key for key in grader_input if isinstance(key, str)])
        grader_input["messages"] = [HumanMessage(content=payload)]
        return grader_input

    def _invoke_grader(
        self,
        state: RubricState,
        iteration: int,
        correction: str | None = None,
        *,
        context: object | None = None,
    ) -> GraderResponse:
        grader = self._ensure_grader()
        metadata = self._grader_trace_metadata()
        self._record_grader_trace_metadata(metadata)
        result = grader.invoke(
            self._grader_input(state, iteration, correction),
            config=self._grader_invocation_config(metadata),
            context=context,
        )
        self._record_grader_trace_metadata(self._grader_trace_metadata(effective_strategy=_strategy_from_result(result)))
        return self._extract_graded(result)

    async def _ainvoke_grader(
        self,
        state: RubricState,
        iteration: int,
        correction: str | None = None,
        *,
        context: object | None = None,
    ) -> GraderResponse:
        grader = self._ensure_grader()
        metadata = self._grader_trace_metadata()
        self._record_grader_trace_metadata(metadata)
        result = await grader.ainvoke(
            self._grader_input(state, iteration, correction),
            config=self._grader_invocation_config(metadata),
            context=context,
        )
        self._record_grader_trace_metadata(self._grader_trace_metadata(effective_strategy=_strategy_from_result(result)))
        return self._extract_graded(result)

    @staticmethod
    def _extract_graded(result: dict[str, Any]) -> GraderResponse:
        graded = result.get("structured_response")
        if graded is None:
            kind = "none"
        elif isinstance(graded, GraderResponse):
            kind = "instance"
        else:
            kind = "dict" if isinstance(graded, dict) else "other"
        answer = _ask("check_graded", kind=kind, type_name=type(graded).__name__)
        return GraderResponse.model_validate(graded) if answer["validate"] else graded

    def _build_grader_payload(self, state: RubricState, iteration: int, correction: str | None = None) -> str:
        return _ask(
            "payload",
            state=_state_values(state),
            entries=_entries(state.get("messages", [])),
            iteration=iteration,
            correction=correction,
        )

    @staticmethod
    def _revision_prompt(evaluation: RubricEvaluation) -> str:
        return _ask("revision_prompt", evaluation=dict(evaluation))

    def _compose_update(self, state: RubricState, evaluation: RubricEvaluation) -> dict[str, Any]:
        return _update(_ask("compose", _Sink().host, state=_state_values(state), evaluation=dict(evaluation)))


def _sanitize_for_payload(content: str) -> str:
    return _ask("sanitize", content=content)


def _entry(message: AnyMessage) -> dict[str, Any]:
    if isinstance(message, HumanMessage):
        role = "human"
    elif isinstance(message, AIMessage):
        role = "ai"
    elif isinstance(message, ToolMessage):
        role = "tool"
    else:
        role = getattr(message, "type", "message")
    return _json_safe(
        {
            "role": role,
            "name": message.name,
            "source": message.additional_kwargs.get("lc_source"),
            "blocks": message.content_blocks,
            "key": message.model_dump() if role == "human" else None,
        }
    )


def _entries(messages: list[AnyMessage]) -> list[dict[str, Any]]:
    return [_entry(message) for message in messages]


def _build_grader_transcript(messages: list[AnyMessage]) -> str:
    return _ask("transcript", entries=_entries(messages))
