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
from deepagents._api.deprecation import deprecated, warn_deprecated
from deepagents._models import resolve_model
from deepagents._tools import _apply_tool_description_overrides
from deepagents._version import _lc_version
from deepagents.backends.protocol import BackendConsumer
from deepagents.backends.state import StateBackend
from deepagents.middleware import filesystem as _filesystem
from deepagents.middleware._fs_interrupt import _build_interrupt_on_from_permissions
from deepagents.middleware import _prompt_caching
from deepagents.middleware._tool_exclusion import _ToolExclusionMiddleware
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.memory import MemoryMiddleware
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware._parent_notifier import _ParentNotifierMiddleware
from deepagents.middleware.async_subagents import AsyncSubAgentMiddleware
from deepagents.middleware.subagents import (
    _DEEP_STACK_KEY,
    _FORK_INSTRUCTIONS_KEY,
    _OWN_KEY,
    _RULES_KEY,
    _SKILLS_KEY,
    SubAgentMiddleware,
    _assemble,
)
from deepagents.middleware.summarization import _DeepAgentsSummarizationMiddleware, create_summarization_middleware
from deepagents.profiles.harness.harness_profiles import _apply_profile_prompt, _harness_profile_for_model, _pack

_missing = _stubs.attribute(__name__)


def __getattr__(name):
    if name == "BASE_AGENT_PROMPT":
        warn_deprecated(**_blood.call("graph.deprecation", name="base_prompt"))
        return _blood.call("graph.base_agent_prompt")
    return _missing(name)


_REQUIRED_MIDDLEWARE_CLASSES = frozenset({FilesystemMiddleware, SubAgentMiddleware})
_REQUIRED_MIDDLEWARE_NAMES = frozenset(cls.__name__ for cls in _REQUIRED_MIDDLEWARE_CLASSES)


def _build_default_model():
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(model_name=_blood.call("graph.default_model"))


@deprecated(**_blood.call("graph.deprecation", name="get_default_model"))
def get_default_model():
    """Get the default model for Deep Agents."""
    return _build_default_model()


_SDK_PACKAGES = ("deepagents", "langchain", "langchain_anthropic", "langchain_aws", "langchain_fireworks", "langchain_openai")


def _class_key(cls):
    """How an exclusion by class names `cls`: the SDK's own by name, any other one by identity too."""
    for name, lazy in _PROMPT_CACHING.items():
        if lazy().excluded_as is cls:
            return name
    return cls.__name__ if cls.__module__.split(".")[0] in _SDK_PACKAGES else f"{cls.__name__}#{id(cls)}"


def _middleware_class(middleware):
    excluded_as = getattr(middleware, "excluded_as", None)
    return _class_key(excluded_as if isinstance(excluded_as, type) else type(middleware))


def _excluded(profile):
    entries = profile.excluded_middleware
    return {
        "excluded_names": sorted(e for e in entries if isinstance(e, str)),
        "excluded_classes": sorted(_class_key(e) for e in entries if isinstance(e, type)),
    }


def _harness(wire, profile, extra):
    """What a harness profile does to one stack, for Blood."""
    return {
        **_excluded(profile),
        "descriptions": dict(profile.tool_description_overrides),
        "extra": [wire.middleware(m) for m in extra],
        "extra_classes": [_middleware_class(m) for m in extra],
        "excluded_tools": sorted(profile.excluded_tools),
    }


def _stack(profile, main, *, general=False, memory=None):
    """What `create_sub_agent` needs to build a deep agent's subagent."""
    return {"profile": profile, "main": main, "general": general, "memory": memory, "extra": profile.materialize_extra_middleware()}


class DeepAgentState(AgentState):
    """AgentState with `DeltaChannel` on messages to reduce checkpoint growth from O(N²) to O(N)."""

    messages: Required[Annotated[list[AnyMessage], DeltaChannel(_messages_delta_reducer, snapshot_frequency=50)]]  # ty: ignore[invalid-argument-type]


def _kind(middleware: Any) -> str | None:
    """The class that gives a middleware permission rules."""
    return next((cls.__name__ for cls in (FilesystemMiddleware, SkillsMiddleware) if isinstance(middleware, cls)), None)


def _rules(middleware: Any) -> list[dict[str, Any]] | None:
    """The permission rules of a middleware that takes them."""
    return [vars(rule) for rule in middleware._permissions] if _kind(middleware) else None


def _inherit(permissions: list[Any] | None, middleware: Sequence[Any]) -> list[Any]:
    """`middleware`, giving the agent's rules to each one Blood says takes them over."""
    out = []
    for m in middleware:
        kind = _kind(m)
        rules = [vars(rule) for rule in permissions or []]
        if kind and _blood.call("graph.inherits_rules", agent=rules, own=_rules(m), kind=kind):
            m = m._with_permissions(list(permissions))
        out.append(m)
    return out


def _interrupts(permissions: list[Any] | None, backend: Any, interrupt_on: Any) -> Any:
    """`interrupt_on` with the entries the permission rules add; the caller's win."""
    generated = _build_interrupt_on_from_permissions(permissions, backend) if permissions else {}
    if not generated:
        return interrupt_on
    return dict(_replace_by_name(list(generated.items()), list((interrupt_on or {}).items()), name=lambda item: item[0]))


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
        base_rules=[_rules(m) if isinstance(m, FilesystemMiddleware) else None for m in base],
        custom_rules=[_rules(m) for m in custom],
        custom_kinds=[_kind(m) for m in custom],
    )
    merged = [(base if pick["from"] == "base" else custom)[pick["at"]] for pick in picks]
    rules = next((m._permissions for m in base if isinstance(m, FilesystemMiddleware) and m._permissions), [])
    return [m._with_permissions(rules) if pick.get("inherits") else m for m, pick in zip(merged, picks, strict=True)]


def _replace_by_name(base: list[Any], custom: list[Any], *, name: Any = lambda m: m.name) -> list[Any]:
    """`base`, those of `custom` replacing the ones of the same name. No permission rules pass over."""
    picks = _blood.call(
        "graph.apply_custom_middleware",
        base=[name(m) for m in base],
        custom=[name(m) for m in custom],
        core_names=None,
        base_rules=[],
        custom_rules=[],
        custom_kinds=[],
    )
    return [(base if pick["from"] == "base" else custom)[pick["at"]] for pick in picks]


def _async_middleware(subagents: Sequence[Any] | None) -> list[AsyncSubAgentMiddleware]:
    remote = [s for s in subagents or [] if "graph_id" in s]
    return [AsyncSubAgentMiddleware(async_subagents=remote)] if remote else []


def _on_backend(middleware: Sequence[Any], model: Any, backend: Any, skills: Any, profile: Any, permissions: Any, memory: Any = None) -> list[Any]:
    """`middleware` with the stack's own middleware over `backend` for the names it does not already hold.

    Blood's own middleware keeps files in the state; one over another backend is this package's.
    """
    middleware = _inherit(permissions, middleware)
    if backend is None:
        return middleware
    held = {m.name for m in middleware}
    added: list[Any] = []
    # Made even when replaced, so a backend that cannot take the rules is refused.
    files = FilesystemMiddleware(backend=backend, custom_tool_descriptions=dict(profile.tool_description_overrides), permissions=permissions)
    if "FilesystemMiddleware" not in held:
        added.append(files)
    if "SummarizationMiddleware" not in held:
        added.append(create_summarization_middleware(model, backend))
    if skills is not None and "SkillsMiddleware" not in held:
        added.append(SkillsMiddleware(backend=backend, sources=skills, permissions=permissions))
    if memory is not None and "MemoryMiddleware" not in held:
        added.append(MemoryMiddleware(backend=backend, sources=list(memory), add_cache_control=True))
    return [*added, *middleware]


def _listed(middleware: list[Any], skills: Any, permissions: Any, memory: Any = None) -> list[Any]:
    """A subagent spec's middleware over the state, with the skills and memory upstream lists on it.

    Blood's stack has a slot of the same name, which these replace.
    """
    held = {m.name for m in middleware}
    added: list[Any] = []
    if skills is not None and "SkillsMiddleware" not in held:
        added.append(SkillsMiddleware(backend=StateBackend(), sources=skills, permissions=permissions))
    if memory is not None and "MemoryMiddleware" not in held:
        added.append(MemoryMiddleware(backend=StateBackend(), sources=list(memory), add_cache_control=True))
    return [*added, *middleware]


def _passed_skills_sources(middleware: Sequence[Any]) -> list[str] | None:
    """The sources of the caller's `SkillsMiddleware` that Blood says stands in for `skills`."""
    at = _blood.call("graph.passed_skills", names=[m.name for m in middleware], kinds=[_kind(m) or "" for m in middleware])
    return None if at is None else middleware[at].sources


def _bind_backend(middleware: Sequence[Any], backend: Any) -> None:
    """Give `backend` to each middleware that asks for the agent's backend."""
    for m in middleware:
        if isinstance(m, BackendConsumer):
            m.bind_backend(backend)


def _subagent_specs(
    model: Any,
    profile: Any,
    tools: Any,
    system_prompt: Any,
    middleware: Sequence[Any],
    interrupt_on: Any,
    subagents: Sequence[Any] | None,
    backend: Any,
    skills: list[str] | None,
    memory: list[str] | None,
    permissions: list[Any] | None,
    bound_backend: Any,
) -> list[dict[str, Any]]:
    """The specs `SubAgentMiddleware` gets, each filled in as Blood's plan says."""
    inherited = {id(m) for m in middleware}
    async_middleware = _async_middleware(subagents)
    main_excluded = _excluded(profile)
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
                "skills": bool(s.get("skills")),
                "own_async": any(isinstance(m, AsyncSubAgentMiddleware) and id(m) not in inherited for m in s.get("middleware", [])),
                "middleware": [m.name for m in s.get("middleware", [])],
            }
            for s in subagents or []
        ],
        extra=[],
    )
    out = []
    for entry in plan["subagents"]:
        spec = subagents[entry["at"]]
        if entry["compiled"]:
            out.append(spec)
            continue
        raw_model = model if entry["inherit_model"] else spec["model"]
        sub_model = resolve_model(raw_model) if isinstance(raw_model, str) else raw_model
        sub_profile = _harness_profile_for_model(sub_model, raw_model if isinstance(raw_model, str) else None)
        own_tools = tools if entry["inherit_tools"] else spec["tools"]
        sub_permissions = spec.get("permissions", permissions)
        filled = {
            **spec,
            "model": sub_model,
            "tools": _apply_tool_description_overrides(own_tools, sub_profile.tool_description_overrides) or [],
            "system_prompt": _apply_profile_prompt(sub_profile, spec.get("system_prompt", "")),
            "interrupt_on": _interrupts(sub_permissions, backend, spec.get("interrupt_on", interrupt_on)),
            _DEEP_STACK_KEY: _stack(sub_profile, main_excluded, memory=list(memory) if entry["forked"] and memory is not None else None),
        }
        if entry["forked"]:
            own = list(spec.get("middleware", []))
            own = _replace_by_name(list(middleware), own) if middleware else own
            _bind_backend(own, bound_backend)
            if async_middleware and not any(m.name == async_middleware[0].name for m in own):
                own = [*async_middleware, *own]
            filled["middleware"] = _on_backend(own, sub_model, backend, skills, sub_profile, sub_permissions, memory)
            filled["system_prompt"] = system_prompt
            filled[_FORK_INSTRUCTIONS_KEY] = spec.get("system_prompt")
        else:
            _bind_backend(filled.get("middleware", []), bound_backend)
            own = [*filled.get("middleware", []), *(m for m in middleware if m.name in entry["borrow"])]
            filled["middleware"] = _on_backend(own, sub_model, backend, spec.get("skills") or None, sub_profile, sub_permissions)
        if backend is None:
            own_skills = skills if entry["forked"] else spec.get("skills") or None
            filled["middleware"] = _listed(filled["middleware"], own_skills, sub_permissions, memory if entry["forked"] else None)
            filled[_RULES_KEY] = sub_permissions
        out.append(filled)
    if general := plan["general_purpose"]:
        sub = profile.general_purpose_subagent
        changes = _blood.call(
            "graph.general_purpose",
            profile=_pack(profile, {}),
            subagent={} if sub is None else {"enabled": sub.enabled, "description": sub.description, "system_prompt": sub.system_prompt},
        )
        if changes["enabled"]:
            stack = _stack(profile, main_excluded, general=True)
            names = _blood.call("middleware.subagents.inherited_names", extra=[m.name for m in stack["extra"]], skills=skills is not None)
            out.insert(
                0,
                {
                    **general,
                    "description": general["description"] if changes["description"] is None else changes["description"],
                    "system_prompt": changes["system_prompt"],
                    "model": model,
                    "tools": _apply_tool_description_overrides(tools, profile.tool_description_overrides) or [],
                    "middleware": _on_backend([m for m in middleware if m.name in names], model, backend, skills, profile, permissions),
                    "interrupt_on": _interrupts(permissions, backend, interrupt_on),
                    _DEEP_STACK_KEY: stack,
                    _SKILLS_KEY: None if backend is not None else skills,
                    _RULES_KEY: permissions if backend is None else None,
                },
            )
    return out


class _Built(AgentMiddleware):
    """A slot Blood fills with its own middleware."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self._name = name

    @property
    def name(self) -> str:
        return self._name


class _BuiltSummarization(_DeepAgentsSummarizationMiddleware):
    """Blood's own summarization slot, which is of this class to an exclusion."""

    def __init__(self) -> None:
        pass


_PROMPT_CACHING = {
    cls._class_name: cls
    for cls in (
        _prompt_caching._LazyAnthropicPromptCachingMiddleware,
        _prompt_caching._LazyBedrockPromptCachingMiddleware,
        _prompt_caching._LazyFireworksPromptCachingMiddleware,
        _prompt_caching._LazyOpenAIPromptCachingMiddleware,
    )
}


def _declared(wire: _agent.Wire, spec: dict[str, Any]) -> AgentMiddleware:
    """The object for one middleware of the stack Blood assembled: the caller's own, or a declaration of Blood's."""
    if spec["tag"] is not None:
        return wire.host.kept(spec["tag"])
    if spec["name"] == _ToolExclusionMiddleware.__name__:
        return _ToolExclusionMiddleware(excluded=frozenset(spec["config"]["excluded"]))
    if cls := _PROMPT_CACHING.get(spec["name"]):
        return cls()
    if spec["name"] == "SummarizationMiddleware":
        return _BuiltSummarization()
    return _Built(spec["name"])


def _list_stacks(specs: list[dict[str, Any]], state_schema: type | None) -> None:
    """List on each declarative spec the stack Blood assembles for it, keeping what Blood was given."""
    for spec in specs:
        if _DEEP_STACK_KEY in spec:
            wire, assembled, _ = _assemble("graph.subagent_stack", spec, state_schema)
            spec[_OWN_KEY] = spec.get("middleware", [])
            spec["middleware"] = [_declared(wire, m) for m in assembled["middleware"]]


def create_agent(
    model: Any,
    *,
    system_prompt: Any,
    tools: Any,
    middleware: Sequence[AgentMiddleware],
    state_schema: type,
    context_schema: type | None,
    checkpointer: Any,
    store: Any,
    wire: _agent.Wire,
    assembled: dict[str, Any],
    schemas: tuple[type, ...],
    video: bool,
    rules: list[Any] | None,
) -> _agent.Agent:
    """The client's side of the agent Blood assembled; `model`, `system_prompt`, `tools` and `middleware` describe it."""
    return _agent.Agent(wire, assembled, store, context_schema, checkpointer, video=video, rules=rules, schemas=schemas)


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
    state_keys = state_schema if state_schema is not None else DeepAgentState
    bound_backend = backend if backend is not None else StateBackend()
    _bind_backend(middleware or (), bound_backend)
    if skills is None:
        skills = _passed_skills_sources(middleware or ())
    if isinstance(backend, StateBackend):
        backend = None
    model_spec = model if isinstance(model, str) else None
    if model is None:
        warn_deprecated(**_blood.call("graph.deprecation", name="model_none"))
        model = _build_default_model()
    else:
        model = resolve_model(model) if isinstance(model, str) else model
    profile = _harness_profile_for_model(model, model_spec)
    wire = _agent.Wire(_blood.Host())
    own_tools = _apply_tool_description_overrides(tools, profile.tool_description_overrides)
    prompt = _blood.call(
        "graph.main_prompt",
        profile=_pack(profile, {}),
        system_prompt=wire.dump(system_prompt) if isinstance(system_prompt, SystemMessage) else system_prompt,
    )
    as_text = not isinstance(system_prompt, SystemMessage)
    if prompt["changed"] or system_prompt == "":
        system_prompt = None if prompt["message"] is None else wire.load(prompt["message"])
    specs = _subagent_specs(model, profile, tools, system_prompt, middleware, interrupt_on, subagents, backend, skills, memory, permissions, bound_backend)
    middleware = _on_backend(middleware, model, backend, skills, profile, permissions, memory)
    interrupt_on = _interrupts(permissions, backend, interrupt_on)
    main = _harness(wire, profile, profile.materialize_extra_middleware())
    general_purpose = any(s.get(_DEEP_STACK_KEY, {}) and s[_DEEP_STACK_KEY]["general"] for s in specs)
    if specs:
        _list_stacks(specs, state_schema)
        task = SubAgentMiddleware(
            backend=backend,
            subagents=specs,
            task_description=profile.tool_description_overrides.get("task"),
            state_schema=state_schema,
        )
        middleware = [task, *middleware]
    given = {m.name for m in middleware}
    stack_own = [_ParentNotifierMiddleware(), *_async_middleware(subagents)]
    middleware = [*(m for m in stack_own if m.name not in given), *middleware]
    schemas = [{"name": None, "channels": wire.channels(state_schema)}] if state_schema is not None else []
    schemas += [{"name": m.name, "channels": wire.channels(m.state_schema)} for m in middleware]
    private = frozenset(
        _blood.call(
            "graph.private_state_keys",
            schemas=schemas,
            memory=None if memory is None else list(memory),
            interrupt_on=wire.encode(interrupt_on),
        )
    )
    for m in middleware:
        if isinstance(m, SubAgentMiddleware):
            m.private_state_keys = m.private_state_keys | private
    agent = _blood.call(
        "graph.create_deep_agent",
        host=wire.host,
        model=wire.host.keep(model),
        model_facts=wire.model_facts(model),
        tools=[wire.tool(t) for t in own_tools or []],
        system_prompt=wire.dump(system_prompt) if isinstance(system_prompt, SystemMessage) else system_prompt,
        middleware=[wire.middleware(m) for m in middleware],
        channels=wire.channels(state_keys),
        name=name,
        has_store=store is not None,
        memory=None if memory is None else list(memory),
        skills=None if backend is not None else skills,
        harness=main,
        middleware_classes=[_middleware_class(m) for m in middleware],
        video=_filesystem.video_dependencies_available(),
        rules=[vars(rule) for rule in permissions or []],
        no_subagents=not specs,
        general_purpose=general_purpose,
        interrupt_on=wire.encode(interrupt_on),
        response_format=wire.response_format(response_format),
        lc_version=_lc_version(),
    )
    built = create_agent(
        model,
        system_prompt=system_prompt.content if as_text and isinstance(system_prompt, SystemMessage) else system_prompt,
        tools=own_tools,
        middleware=[_declared(wire, spec) for spec in agent["middleware"]],
        state_schema=state_keys,
        context_schema=context_schema,
        checkpointer=checkpointer,
        store=store,
        wire=wire,
        assembled=agent,
        schemas=(state_keys, *(m.state_schema for m in middleware)),
        video=_filesystem.video_dependencies_available(),
        rules=permissions if backend is None else None,
    )
    return built.with_config(_blood.call("graph.run_config", name=name, version=_lc_version()))
