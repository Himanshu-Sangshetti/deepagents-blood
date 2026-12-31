"""`deepagents.graph`, answered by Blood. Declarations and marshalling only; see `_agent.py`."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any, Required

from langchain.agents import AgentState
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import AnyMessage, SystemMessage
from langgraph.channels.delta import DeltaChannel
from langgraph.graph.message import _messages_delta_reducer

import deepagents._agent as _agent
from deepagents import _blood, _stubs
from deepagents.backends.state import StateBackend
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware.summarization import create_summarization_middleware
from deepagents.middleware.subagents import _DEEP_STACK_KEY, _FORK_INSTRUCTIONS_KEY, _SKILLS_KEY, SubAgentMiddleware

__getattr__ = _stubs.attribute(__name__)


class DeepAgentState(AgentState):
    """AgentState with `DeltaChannel` on messages to reduce checkpoint growth from O(N²) to O(N)."""

    messages: Required[Annotated[list[AnyMessage], DeltaChannel(_messages_delta_reducer, snapshot_frequency=50)]]  # ty: ignore[invalid-argument-type]


def _rules(middleware: AgentMiddleware[Any, Any, Any]) -> list[dict[str, Any]] | None:
    """The permission rules of a middleware that takes them."""
    return [vars(rule) for rule in middleware._permissions] if isinstance(middleware, FilesystemMiddleware) else None


def _apply_custom_middleware(
    base: list[AgentMiddleware[Any, Any, Any]],
    custom: Sequence[AgentMiddleware[Any, Any, Any]],
    *,
    core_names: set[str] | None = None,
) -> list[AgentMiddleware[Any, Any, Any]]:
    """Merge custom middleware into the base stack by name."""
    picks = _blood.call(
        "graph.apply_custom_middleware",
        base=[m.name for m in base],
        custom=[m.name for m in custom],
        core_names=None if core_names is None else sorted(core_names),
        base_rules=[_rules(m) for m in base],
        custom_rules=[_rules(m) for m in custom],
    )
    merged = [(base if pick["from"] == "base" else custom)[pick["at"]] for pick in picks]
    rules = next((m._permissions for m in base if _rules(m)), [])
    return [m._with_permissions(rules) if pick.get("inherits") else m for m, pick in zip(merged, picks, strict=True)]


def _replace_by_name(base: list[Any], custom: list[Any]) -> list[Any]:
    """A fork's middleware: the agent's, its own replacing those of the same name. No permission rules pass over."""
    picks = _blood.call(
        "graph.apply_custom_middleware",
        base=[m.name for m in base],
        custom=[m.name for m in custom],
        core_names=None,
        base_rules=[],
        custom_rules=[],
    )
    return [(base if pick["from"] == "base" else custom)[pick["at"]] for pick in picks]


def _on_backend(middleware: Sequence[Any], model: Any, backend: Any, skills: Any) -> list[Any]:
    """`middleware` with the stack's own middleware over `backend` for the names it does not already hold.

    Blood's own middleware keeps files in the state; one over another backend is this package's.
    """
    if backend is None:
        return list(middleware)
    held = {m.name for m in middleware}
    added: list[Any] = []
    if "FilesystemMiddleware" not in held:
        added.append(FilesystemMiddleware(backend=backend))
    if "SummarizationMiddleware" not in held:
        added.append(create_summarization_middleware(model, backend))
    if skills is not None and "SkillsMiddleware" not in held:
        added.append(SkillsMiddleware(backend=backend, sources=skills))
    return [*added, *middleware]


def _subagent_specs(
    model: Any,
    tools: Any,
    system_prompt: Any,
    middleware: Sequence[Any],
    subagents: Sequence[Any] | None,
    backend: Any,
    skills: list[str] | None,
) -> list[dict[str, Any]]:
    """The specs `SubAgentMiddleware` gets, each filled in as Blood's plan says."""
    plan = _blood.call(
        "middleware.subagents.plan",
        specs=[
            {
                "name": s["name"],
                "mode": s.get("mode"),
                "compiled": "runnable" in s,
                "has_model": "model" in s,
                "has_tools": "tools" in s,
                "graph_id": "graph_id" in s,
                "permissions": "permissions" in s,
                "skills": bool(s.get("skills")),
            }
            for s in subagents or []
        ],
    )
    out = []
    if general := plan["general_purpose"]:
        inherited = [m for m in middleware if m.name in plan["general_purpose_inherits"]]
        inherited = _on_backend(inherited, model, backend, skills)
        own_skills = None if backend is not None else skills
        out.append(
            {**general, "model": model, "tools": list(tools or []), "middleware": inherited, _DEEP_STACK_KEY: True, _SKILLS_KEY: own_skills}
        )
    for entry in plan["subagents"]:
        spec = subagents[entry["at"]]
        if entry["compiled"]:
            out.append(spec)
            continue
        filled = {
            **spec,
            "model": model if entry["inherit_model"] else spec["model"],
            "tools": list((tools if entry["inherit_tools"] else spec["tools"]) or []),
            "system_prompt": spec.get("system_prompt", ""),
            _DEEP_STACK_KEY: True,
        }
        if entry["forked"]:
            own = list(spec.get("middleware", []))
            filled["middleware"] = _replace_by_name(list(middleware), own) if middleware else own
            filled["system_prompt"] = system_prompt
            filled[_FORK_INSTRUCTIONS_KEY] = spec.get("system_prompt")
        else:
            filled["middleware"] = _on_backend(filled.get("middleware", []), filled["model"], backend, spec.get("skills") or None)
        if backend is None:
            filled[_SKILLS_KEY] = skills if entry["forked"] else spec.get("skills") or None
        out.append(filled)
    return out


def create_deep_agent(
    model: Any = None,
    tools: Sequence[Any] | None = None,
    *,
    system_prompt: str | SystemMessage | None = None,
    middleware: Sequence[Any] = (),
    subagents: Sequence[Any] | None = None,
    skills: list[str] | None = None,
    memory: list[str] | None = None,
    permissions: list[Any] | None = None,
    backend: Any | None = None,
    interrupt_on: dict[str, Any] | None = None,
    response_format: Any | None = None,
    state_schema: type[Any] | None = None,
    context_schema: type[Any] | None = None,
    checkpointer: Any | None = None,
    store: Any | None = None,
    debug: bool = False,
    name: str | None = None,
    cache: Any | None = None,
) -> _agent.Agent:
    """Create a deep agent."""
    unported = {
        "model=None or a model name": model is None or isinstance(model, str),
        "memory with a backend": memory is not None and backend is not None and not isinstance(backend, StateBackend),
        "permissions": permissions is not None,
        "interrupt_on": interrupt_on is not None,
        "response_format": response_format is not None,
        "checkpointer": checkpointer is not None,
    }
    for option, given in unported.items():
        if given:
            raise _blood.NotPortedError(f"create_deep_agent({option}) is not ported to Blood")
    state_keys = state_schema if state_schema is not None else DeepAgentState
    if isinstance(backend, StateBackend):
        backend = None
    task = SubAgentMiddleware(
        backend=backend,
        subagents=_subagent_specs(model, tools, system_prompt, _on_backend(middleware, model, backend, skills), subagents, backend, skills),
        state_schema=state_schema,
    )
    middleware = [task, *_on_backend(middleware, model, backend, skills)]
    wire = _agent.Wire(_blood.Host())
    schemas = [{"name": None, "channels": wire.channels(state_schema)}] if state_schema is not None else []
    schemas += [{"name": m.name, "channels": wire.channels(m.state_schema)} for m in middleware]
    private = frozenset(
        _blood.call("graph.private_state_keys", schemas=schemas, memory=None if memory is None else list(memory))
    )
    for m in middleware:
        if isinstance(m, SubAgentMiddleware):
            m.private_state_keys = m.private_state_keys | private
    agent = _blood.call(
        "graph.create_deep_agent",
        host=wire.host,
        model=wire.host.keep(model),
        model_facts=wire.model_facts(model),
        tools=[wire.tool(t) for t in tools or []],
        system_prompt=wire.dump(system_prompt) if isinstance(system_prompt, SystemMessage) else system_prompt,
        middleware=[wire.middleware(m) for m in middleware],
        channels=wire.channels(state_keys),
        name=name,
        has_store=store is not None,
        memory=None if memory is None else list(memory),
        skills=None if backend is not None else skills,
    )
    return _agent.Agent(wire, agent, store, context_schema)
