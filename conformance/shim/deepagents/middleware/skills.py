"""`deepagents.middleware.skills`, answered by Blood. Declarations and marshalling only."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import copy
from typing import Annotated, Any, NotRequired, TypedDict

from langchain.agents import AgentState
from langchain.agents.middleware.types import (
    AgentMiddleware,
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
    OmitFromOutput,
    PrivateStateAttr,
    ToolCallRequest,
    TracePolicy,
    omit_payload,
)
from langchain_core.messages import HumanMessage, ToolMessage, add_notification_metadata
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool as create_tool
from langgraph.runtime import Runtime, get_runtime
from langgraph.types import Command, Overwrite

import deepagents._agent as _agent
from deepagents import _blood
from deepagents.backends.protocol import FileDownloadResponse, LsResult, _encode_files
from deepagents.middleware._fs_host import GlobPool, describe, operations
from deepagents.middleware._tool_disclosure import DEFER_LOADING, ToolDisclosure, disclose_tools, tool_name
from deepagents.middleware._utils import append_to_system_message

logger = logging.getLogger(__name__)


def _graph_runtime(request: ToolCallRequest) -> Any:
    """LangGraph's runtime, or the tool call's own where Blood runs the graph."""
    try:
        return get_runtime()
    except RuntimeError:
        return Runtime(context=request.runtime.context, store=request.runtime.store)


def _call(name: str, /, **params: Any) -> Any:
    return _blood.call(f"middleware.skills.{name}", **params)


def _logged(reply: dict[str, Any]) -> Any:
    for level, text in reply["logs"]:
        logger.log(getattr(logging, level.upper()), "%s", text)
    return reply["value"]


_CONSTANTS = _call("constants")
MAX_SKILL_FILE_SIZE: int = _CONSTANTS["MAX_SKILL_FILE_SIZE"]
MAX_SKILLS_LOAD_WARNINGS: int = _CONSTANTS["MAX_SKILLS_LOAD_WARNINGS"]
MAX_SKILL_LOAD_WARNING_LENGTH: int = _CONSTANTS["MAX_SKILL_LOAD_WARNING_LENGTH"]
MAX_SKILL_NAME_LENGTH: int = _CONSTANTS["MAX_SKILL_NAME_LENGTH"]
MAX_SKILL_DESCRIPTION_LENGTH: int = _CONSTANTS["MAX_SKILL_DESCRIPTION_LENGTH"]
MAX_SKILL_COMPATIBILITY_LENGTH: int = _CONSTANTS["MAX_SKILL_COMPATIBILITY_LENGTH"]
SKILLS_SYSTEM_PROMPT: str = _CONSTANTS["SKILLS_SYSTEM_PROMPT"]

SkillToolResolver = Callable[[str, Any], "Sequence[BaseTool] | Awaitable[Sequence[BaseTool]]"]
SkillSource = str | tuple[str, str]


class SkillMetadata(TypedDict):
    """Metadata for a skill per Agent Skills specification."""

    path: str
    name: str
    description: str
    license: str | None
    compatibility: str | None
    metadata: dict[str, str]
    allowed_tools: list[str]


def _append_skill_names(left: list[str] | None, right: list[str] | None) -> list[str]:
    return _call("append_names", left=left, right=right)


class SkillsState(AgentState):
    """State for the skills middleware."""

    pinned_skills: NotRequired[Annotated[list[str], OmitFromOutput, _append_skill_names]]
    skills_metadata: NotRequired[Annotated[list[SkillMetadata] | None, OmitFromOutput]]
    skills_load_errors: NotRequired[Annotated[list[str], PrivateStateAttr]]
    _skill_tools_disclosed: NotRequired[Annotated[dict[str, str], PrivateStateAttr]]


class SkillsStateUpdate(TypedDict):
    """State update for the skills middleware."""

    skills_metadata: list[SkillMetadata]
    skills_load_errors: NotRequired[list[str]]


def _source(source: object) -> list[str]:
    """A source's path and label."""
    if isinstance(source, str):
        return _call("source", text=source)
    items = [item if isinstance(item, str) else None for item in source]
    return _call("source", tuple=items, repr=repr(source))


def _validate_skill_name(name: str, directory_name: str) -> tuple[bool, str]:
    return tuple(_call("validate_name", name=name, directory=directory_name))


def _plain(value: object) -> Any:
    """Frontmatter as JSON, for the tests that hand it over already parsed."""
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _validate_metadata(raw: object, skill_path: str) -> dict[str, str]:
    return _logged(_call("validate_metadata", raw=_plain(raw), path=skill_path))


def _format_skill_annotations(skill: SkillMetadata) -> str:
    return _call("annotations", skill=skill)


def _parse_skill_metadata(content: str, skill_path: str, directory_name: str) -> SkillMetadata | None:
    return _logged(_call("parse", content=content, path=skill_path, directory=directory_name))


def _download(response: FileDownloadResponse) -> dict[str, Any]:
    content = None if response.content is None else _encode_files([(response.path, response.content)])[0]["content"]
    return {"path": response.path, "error": response.error, "content": content}


def _skill_metadata_from_response(response: FileDownloadResponse, skill_dir_path: str, skill_md_path: str) -> SkillMetadata | None:
    return _logged(_call("from_download", response=_download(response), directory=skill_dir_path, path=skill_md_path))


def _list_params(backend: Any, source_path: str, *, is_async: bool) -> dict[str, Any]:
    host = _blood.Host()
    host.operations = operations(host, backend, GlobPool(), is_async=is_async)
    return {"host": host, "source": source_path}


def _list_skills_with_errors(backend: Any, source_path: str) -> dict[str, Any]:
    return _logged(_call("list", **_list_params(backend, source_path, is_async=False)))


async def _alist_skills_with_errors(backend: Any, source_path: str) -> dict[str, Any]:
    return _logged(await _blood.acall("middleware.skills.list", **_list_params(backend, source_path, is_async=True)))


def _list_skills(backend: Any, source_path: str) -> list[SkillMetadata]:
    return _list_skills_with_errors(backend, source_path)["skills"]


async def _alist_skills(backend: Any, source_path: str) -> list[SkillMetadata]:
    return (await _alist_skills_with_errors(backend, source_path))["skills"]


def _checked(name: str, result: object) -> list[BaseTool]:
    sequence = isinstance(result, Sequence) and not isinstance(result, str)
    items = [
        {"name": item.name if isinstance(item, BaseTool) else None, "type": type(item).__name__} for item in (result if sequence else ())
    ]
    keep = _call("checked", name=name, sequence=sequence, type_name=type(result).__name__, items=items)
    return [result[at] for at in keep]


def _call_resolver(resolver: SkillToolResolver, name: str, runtime: Any) -> list[BaseTool]:
    result = resolver(name, runtime)
    if inspect.isawaitable(result):
        close = getattr(result, "close", None)
        if callable(close):
            close()
        _call("awaitable", name=name)
    return _checked(name, result)


async def _acall_resolver(resolver: SkillToolResolver, name: str, runtime: Any) -> list[BaseTool]:
    result = resolver(name, runtime)
    if inspect.isawaitable(result):
        result = await result
    return _checked(name, result)


def _normalize_skill_tools(tools: Any) -> SkillToolResolver:
    sequence = tools is None or isinstance(tools, Sequence)
    entries = list(tools or ()) if sequence else []
    converted = [e if isinstance(e, (BaseTool, dict)) else create_tool(e) for e in entries]
    kind = _call(
        "tools",
        sequence=sequence,
        tool=isinstance(tools, BaseTool),
        callable=callable(tools),
        type_name=type(tools).__name__,
        has_dict=any(isinstance(e, dict) for e in converted),
        names=[t.name for t in converted if isinstance(t, BaseTool)],
    )
    if kind == "resolver":
        return tools
    by_name = {t.name: t for t in converted}

    def resolve_by_exact_name(name: str, runtime: Any) -> list[BaseTool]:  # noqa: ARG001
        return [by_name[name]] if name in by_name else []

    return resolve_by_exact_name


class SkillsMiddleware(AgentMiddleware):
    """Loads skills from a backend, lists them in the system prompt and pins them by name."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = SkillsState

    def __init__(
        self,
        *,
        backend: Any,
        sources: Sequence[SkillSource],
        system_prompt: str | None = SKILLS_SYSTEM_PROMPT,
        tools: Any = None,
        permissions: Sequence[Any] | None = None,
    ) -> None:
        is_text = system_prompt is None or isinstance(system_prompt, str)
        _call("init", system_prompt=system_prompt if is_text else None, prompt_type=None if is_text else type(system_prompt).__name__)
        self._backend = backend
        parsed = [_source(s) for s in sources]
        self.sources: list[str] = [path for path, _ in parsed]
        self.source_labels: list[str] = [label for _, label in parsed]
        self.system_prompt_template = system_prompt
        self._skill_tool_resolver = _normalize_skill_tools(tools)
        self._permissions = list(permissions or [])

    def _with_permissions(self, permissions: Sequence[Any]) -> SkillsMiddleware:
        configured = copy(self)
        configured._permissions = list(permissions)
        return configured

    # The system prompt

    def format_skills_locations(self) -> str:
        """Render the `{skills_locations}` slot of the system prompt."""
        return _call("locations", sources=self.sources, labels=self.source_labels)

    def format_skills_list(self, skills: list[SkillMetadata]) -> str:
        """Render the `{skills_list}` slot of the system prompt."""
        return _call("listing", skills=skills, sources=self.sources)

    def _format_skills_locations(self) -> str:
        return self.format_skills_locations()

    def _format_skills_list(self, skills: list[SkillMetadata]) -> str:
        return self.format_skills_list(skills)

    def _format_skills_load_warnings(self, errors: list[str]) -> str:
        return _call("warnings", errors=errors)

    def modify_request(self, request: ModelRequest) -> ModelRequest:
        """Append the skills section to the request's system message."""
        if self.system_prompt_template is None:
            return request
        section = _call(
            "section",
            template=self.system_prompt_template,
            locations=self._format_skills_locations(),
            list=self._format_skills_list(request.state.get("skills_metadata") or []),
            warnings=self._format_skills_load_warnings(request.state.get("skills_load_errors", [])),
            backend=describe(self._backend),
        )
        return request.override(system_message=append_to_system_message(request.system_message, section))

    # Loading

    def _to_load(self, state: Mapping[str, Any]) -> list[str] | None:
        return _call("to_load", metadata=state.get("skills_metadata"), sources=self.sources)

    def before_agent(self, state: SkillsState, runtime: Any, config: RunnableConfig) -> SkillsStateUpdate | None:  # noqa: ARG002
        sources = self._to_load(state)
        if sources is None:
            return None
        listed = [_list_skills_with_errors(self._backend, source) for source in sources]
        return _logged(_call("merge", sources=listed))

    async def abefore_agent(self, state: SkillsState, runtime: Any, config: RunnableConfig) -> SkillsStateUpdate | None:  # noqa: ARG002
        sources = self._to_load(state)
        if sources is None:
            return None
        listed = await asyncio.gather(*(_alist_skills_with_errors(self._backend, s) for s in sources), return_exceptions=True)
        for outcome in listed:
            if isinstance(outcome, BaseException):
                raise outcome
        return _logged(_call("merge", sources=listed))

    # Pinning

    def _pin_plan(self, state: Mapping[str, Any]) -> dict[str, Any] | None:
        reply = _call(
            "pin_plan",
            names=list(state.get("pinned_skills") or []),
            skills=state.get("skills_metadata") or [],
            rules=[vars(rule) for rule in self._permissions],
            backend=describe(self._backend),
        )
        return None if reply is None else _logged(reply)

    @staticmethod
    def _pin_update(plan: dict[str, Any], responses: list[FileDownloadResponse]) -> dict[str, Any]:
        raw = _logged(_call("pin", skills=plan["skills"], responses=[_download(r) for r in responses]))
        update: dict[str, Any] = {"pinned_skills": Overwrite([])}
        messages = [
            add_notification_metadata(
                HumanMessage(content=m["content"], additional_kwargs={"skill": m["additional_kwargs"]["skill"]}),
                source=m["additional_kwargs"]["lc_source"],
            )
            for m in raw
        ]
        if messages:
            update["messages"] = messages
        return update

    def before_model(self, state: SkillsState, runtime: Any) -> dict[str, Any] | None:  # noqa: ARG002
        plan = self._pin_plan(state)
        if plan is None:
            return None
        return self._pin_update(plan, self._backend.download_files(plan["paths"]) if plan["skills"] else [])

    async def abefore_model(self, state: SkillsState, runtime: Any) -> dict[str, Any] | None:  # noqa: ARG002
        plan = self._pin_plan(state)
        if plan is None:
            return None
        return self._pin_update(plan, await self._backend.adownload_files(plan["paths"]) if plan["skills"] else [])

    # Skill tools

    @staticmethod
    def _reads(request: ModelRequest) -> tuple[list[dict[str, Any]], list[str]]:
        """The reads of skills that name tools, and the include names to resolve."""
        wire = _agent.Wire(_blood.Host())
        messages = [wire.dump(m) for m in request.messages]
        reads = _call("find_reads", messages=messages, skills=request.state.get("skills_metadata") or [])
        names = _call("unclaimed", reads=reads, present=[tool_name(t) for t in request.tools])
        return reads, names

    @staticmethod
    def _disclose(
        request: ModelRequest, reads: list[dict[str, Any]], resolved: dict[str, list[BaseTool]]
    ) -> tuple[ModelRequest, dict[str, str]]:
        present = {tool_name(t): t for t in request.tools}
        facts = [
            {
                "name": name,
                "callable": isinstance(t, BaseTool),
                "deferred": isinstance(t, BaseTool) and (t.extras or {}).get(DEFER_LOADING) is True,
            }
            for name, t in present.items()
        ]
        planned = _logged(
            _call("plan", reads=reads, tools=facts, resolved={k: [t.name for t in v] for k, v in resolved.items()})
        )
        disclosure = ToolDisclosure()
        includes = {}
        for entry in planned:
            name = entry["name"]
            if entry["added"]:
                disclosure.added[name] = next(t for t in resolved[entry["include"]] if t.name == name)
                includes[name] = entry["include"]
            else:
                disclosure.deferred[name] = present[name]
            disclosure.anchors[name] = entry["anchor"]
        request = disclose_tools(request, disclosure)
        return request, _call("record", names=list(disclosure.added), includes=includes)

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ExtendedModelResponse:
        request = self.modify_request(request)
        reads, names = self._reads(request)
        resolved = {name: _call_resolver(self._skill_tool_resolver, name, request.runtime) for name in names}
        request, record = self._disclose(request, reads, resolved)
        return ExtendedModelResponse(model_response=handler(request), command=Command(update={"_skill_tools_disclosed": record}))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ExtendedModelResponse:
        request = self.modify_request(request)
        reads, names = self._reads(request)
        tools = await asyncio.gather(*(_acall_resolver(self._skill_tool_resolver, n, request.runtime) for n in names))
        request, record = self._disclose(request, reads, dict(zip(names, tools, strict=True)))
        return ExtendedModelResponse(
            model_response=await handler(request), command=Command(update={"_skill_tools_disclosed": record})
        )

    @staticmethod
    def _include_name(request: ToolCallRequest) -> str | None:
        if request.tool is not None:
            return None
        return _call("disclosed_record", record=request.state.get("_skill_tools_disclosed")).get(request.tool_call["name"])

    @staticmethod
    def _with_disclosed_skill_tool(request: ToolCallRequest, include_name: str, tools: Sequence[BaseTool]) -> ToolCallRequest:
        name = request.tool_call["name"]
        tool = next((t for t in tools if t.name == name), None)
        if tool is None:
            logger.warning("%s", _call("missing_tool", name=name, include=include_name))
            return request
        return request.override(tool=tool)

    def wrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], ToolMessage | Command]) -> Any:
        include_name = self._include_name(request)
        if include_name is None:
            return handler(request)
        tools = _call_resolver(self._skill_tool_resolver, include_name, _graph_runtime(request))
        return handler(self._with_disclosed_skill_tool(request, include_name, tools))

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[Any]]) -> Any:
        include_name = self._include_name(request)
        if include_name is None:
            return await handler(request)
        tools = await _acall_resolver(self._skill_tool_resolver, include_name, _graph_runtime(request))
        return await handler(self._with_disclosed_skill_tool(request, include_name, tools))


def disclosed_skill_tool_names(state: Mapping[str, object]) -> frozenset[str]:
    """Return the names of the skill tools disclosed to the latest model call."""
    return frozenset(_call("disclosed_record", record=state.get("_skill_tools_disclosed")))


__all__ = ["SkillMetadata", "SkillToolResolver", "SkillsMiddleware", "SkillsState", "disclosed_skill_tool_names"]
