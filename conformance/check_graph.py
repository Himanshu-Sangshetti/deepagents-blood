"""Compare what `create_deep_agent` assembles with upstream on the same options.

Each case records every stack that is built (the agent's and its subagents'), the backend given to middleware, the
bound config, the tools and the system prompt. Upstream's own tests read most of these by patching its graph builder,
which Blood does not have. No network calls.

    .venv/bin/python conformance/check_graph.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Any
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"
SEEN: list[Any] = []
RAN: list[str] = []
BOUND: list[str] = []
TOOLS: list[Any] = []
CASES: dict[str, Any] = {}
SKILL = "---\nname: s-one\ndescription: Does one.\n---\nbody\n"

warnings.filterwarnings("ignore")

if len(sys.argv) > 1:
    from langchain.agents.middleware import AgentMiddleware, ModelFallbackMiddleware, TodoListMiddleware
    from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
    from langchain_aws.middleware.prompt_caching import BedrockPromptCachingMiddleware
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage, SystemMessage
    from langchain_core.tools import tool
    from langchain_core.utils.function_calling import convert_to_openai_tool
    from langchain_openai.middleware import OpenAIPromptCachingMiddleware

    from langgraph.types import Command, Overwrite

    import deepagents.graph as graph
    from deepagents import GeneralPurposeSubagentProfile, HarnessProfile, create_deep_agent, register_harness_profile
    from deepagents.backends.filesystem import FilesystemBackend
    from deepagents.backends.state import StateBackend
    from deepagents.middleware.skills import SkillsMiddleware
    from deepagents.middleware.summarization import SummarizationMiddleware, _DeepAgentsSummarizationMiddleware
    from deepagents.profiles.harness.harness_profiles import _HARNESS_PROFILES

    try:
        from langchain_fireworks.middleware.prompt_caching import FireworksPromptCachingMiddleware
    except ImportError:
        FireworksPromptCachingMiddleware = None

    if str(SHIM) in graph.__file__:
        from deepagents import _blood

        _call = _blood.call

        def _recorded(method, **params):
            out = _call(method, **params)
            if method in ("graph.create_deep_agent", "graph.create_sub_agent"):
                names = [m["name"] for m in out["middleware"]]
                missing = [f"MISSING {out['missing_middleware']}"] if out.get("missing_middleware") else []
                SEEN.append([str(out.get("name") or params.get("name")), names + missing])
            return out

        _blood.call = _recorded
    else:
        import deepagents.middleware.subagents as subagents

        def _wrap(real):
            def recorded(*args, **kwargs):
                SEEN.append([str(kwargs.get("name")), [m.name for m in kwargs.get("middleware", [])]])
                return real(*args, **kwargs)

            return recorded

        graph.create_agent = _wrap(graph.create_agent)
        subagents.create_agent = _wrap(subagents.create_agent)

    class Model(GenericFakeChatModel):
        seen: list = []

        def bind_tools(self, tools, **kwargs):
            described = [convert_to_openai_tool(t)["function"] for t in tools]
            TOOLS.append(sorted([t["name"], t.get("description", "")] for t in described))
            return self

        def _generate(self, messages, *args, **kwargs):
            self.seen.append([m.content for m in messages if isinstance(m, SystemMessage)])
            return super()._generate(messages, *args, **kwargs)

    class Bound(AgentMiddleware):
        def __init__(self, label="Bound"):
            super().__init__()
            self.label = label

        @property
        def name(self):
            return self.label

        def bind_backend(self, backend):
            BOUND.append(f"{self.label} {type(backend).__name__}")

    class Extra(graph.DeepAgentState):
        note: str

    def mw(name):
        return type(name, (AgentMiddleware,), {})()

    @tool
    def look(q: str) -> str:
        """Look."""
        return q

    def writing(hook, give, how):
        def write(self, state, runtime):
            StateBackend().write("/w", "x")
            return give()

        async def awrite(self, state, runtime):
            await StateBackend().awrite("/w", "x")
            return give()

        method = {f"a{hook}": awrite} if how == "async" else {hook: write}
        return type("Writing", (AgentMiddleware,), method)()

    def sub(**extra):
        return {"name": "researcher", "description": "d", "system_prompt": "You research.", **extra}

    def case(name, profile=None, *, replies=(), files=None, rebound=None, asynchronous=False, others=None, given=None, **kwargs):
        run = {"replies": replies, "files": files, "rebound": rebound, "asynchronous": asynchronous,
               "others": others or {}, "given": given or {}}
        CASES[name] = (profile, kwargs, run)

    case("plain")
    case("tool", tools=[look])
    case("custom", middleware=[mw("CustomMW")])
    case("replace_summ", middleware=[mw("SummarizationMiddleware")])
    case("replace_anthro", middleware=[mw("AnthropicPromptCachingMiddleware")])
    case("replace_skills", middleware=[mw("SkillsMiddleware")])
    case("todo", middleware=[mw("TodoListMiddleware")])
    case("sub", subagents=[sub()])
    case("sub_mw", subagents=[sub(middleware=[mw("TodoListMiddleware"), mw("SummarizationMiddleware")])], middleware=[mw("CustomMW")])
    case("sub_fork", subagents=[sub(mode="fork", middleware=[mw("Own")])], middleware=[mw("CustomMW")])
    case("sub_interrupt", subagents=[sub()], interrupt_on={"look": True}, tools=[look])
    case("skills", skills=["/skills/"], middleware=[mw("CustomMW")], subagents=[sub(skills=["/s/"])])
    case("skills_custom", skills=["/skills/"], middleware=[mw("SkillsMiddleware")], subagents=[sub(middleware=[mw("SkillsMiddleware")]), {**sub(mode="fork"), "name": "f"}])
    case("memory", memory=["/AGENTS.md"], subagents=[sub(mode="fork")])
    case("x_extra", HarnessProfile(extra_middleware=[mw("TodoListMiddleware")]), subagents=[sub()], skills=["/s/"])
    case("x_excluded_tools", HarnessProfile(excluded_tools=frozenset({"execute"})), subagents=[sub(), {**sub(mode="fork"), "name": "f"}], middleware=[mw("CustomMW")])
    case("x_excl_name", HarnessProfile(excluded_middleware=frozenset({"SummarizationMiddleware"})), subagents=[sub()])
    case("x_excl_user", HarnessProfile(excluded_middleware=frozenset({"CustomMW"})), middleware=[mw("CustomMW")], subagents=[sub()])
    case("x_excl_memory", HarnessProfile(excluded_middleware=frozenset({"MemoryMiddleware"})), memory=["/AGENTS.md"])
    case("x_excl_hitl", HarnessProfile(excluded_middleware=frozenset({"HumanInTheLoopMiddleware"})), interrupt_on={"look": True}, tools=[look])
    case("x_excl_unsupported", HarnessProfile(excluded_middleware=frozenset({"UnsupportedContentMiddleware"})))
    case("x_excl_extra", HarnessProfile(extra_middleware=[mw("Extra")], excluded_middleware=frozenset({"Extra"})), subagents=[sub()])
    case("x_gp_off", HarnessProfile(general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False)))
    case("x_gp_off_excl_sub", HarnessProfile(general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False), excluded_middleware=frozenset({"PatchToolCallsMiddleware"})), subagents=[sub()])
    case("x_prompt", HarnessProfile(base_system_prompt="Base.", system_prompt_suffix=""), system_prompt="User.", subagents=[sub()])
    case("x_sysmsg", HarnessProfile(system_prompt_suffix="Extra."), system_prompt=SystemMessage(content=[{"type": "text", "text": "U", "cache_control": {"type": "ephemeral"}}]))
    case("x_desc", HarnessProfile(tool_description_overrides={"ls": "LS!", "task": "T {available_agents}", "look": "LOOK"}), tools=[look], subagents=[sub()])
    case("emptyprompt", system_prompt="")


    case("replace_skills_no_sources", middleware=[mw("SkillsMiddleware")], subagents=[sub()])
    for label, extra in {"inherits": {}, "own_tools": {"tools": []}, "own_search": {"middleware": [mw("ToolSearchMiddleware")]},
                         "own_search_and_tools": {"tools": [], "middleware": [mw("ToolSearchMiddleware")]},
                         "fork": {"mode": "fork"}, "fork_tools": {"mode": "fork", "tools": []}}.items():
        case(f"search_{label}", middleware=[mw("ToolSearchMiddleware"), mw("CustomMW")], subagents=[sub(**extra)], skills=["/s/"])
    case("x_excl_search", HarnessProfile(excluded_middleware=frozenset({"ToolSearchMiddleware"})), middleware=[mw("ToolSearchMiddleware")], subagents=[sub()])
    for cls in (AnthropicPromptCachingMiddleware, BedrockPromptCachingMiddleware, FireworksPromptCachingMiddleware,
                OpenAIPromptCachingMiddleware, TodoListMiddleware):
        if cls is not None:
            case(f"x_class_{cls.__name__}", HarnessProfile(excluded_middleware=frozenset({cls})),
                 middleware=[TodoListMiddleware()], subagents=[sub()])
    case("x_sub_own_profile", HarnessProfile(extra_middleware=[mw("OwnExtra")], excluded_tools=frozenset({"execute"}),
                                             tool_description_overrides={"ls": "OWN"}),
         subagents=[sub(model="prov:m")])
    case("state_schema", state_schema=Extra, subagents=[sub()])
    skill_root = tempfile.mkdtemp()
    Path(skill_root, "skills/s-one").mkdir(parents=True)
    Path(skill_root, "skills/s-one/SKILL.md").write_text(SKILL)
    on_disk = FilesystemBackend(root_dir=skill_root, virtual_mode=True)
    task = AIMessage("", tool_calls=[{"name": "task", "args": {"description": "x", "subagent_type": "general-purpose"}, "id": "1"}])
    delegated = [task, AIMessage("sub")]
    case("skills_passed_disk", replies=delegated, middleware=[SkillsMiddleware(backend=on_disk, sources=["/skills/"])])
    case("skills_passed_state", replies=delegated, files={"/skills/s-one/SKILL.md": {"content": SKILL, "encoding": "utf-8"}},
         middleware=[SkillsMiddleware(backend=StateBackend(), sources=["/skills/"])])
    data = {"content": "r", "encoding": "utf-8"}
    for hook in ("before_agent", "after_model"):
        for label, give in {
            "none": lambda: None,
            "update": lambda: {"files": {"/r": data}},
            "same_path": lambda: {"files": {"/w": data}},
            "command": lambda: Command(update={"files": {"/r": data}}),
            "commands": lambda: [Command(update={"files": {"/r": data}}), Command(update={"files": {"/s": data}})],
            "overwrite": lambda: {"files": Overwrite({"/r": data})},
            "command_overwrite": lambda: Command(update={"files": Overwrite({"/r": data})}),
        }.items():
            for how in ("sync", "async"):
                case(f"writes_{hook}_{label}_{how}", middleware=[writing(hook, give, how)], asynchronous=how == "async",
                     files={"/old": data})
    case("limit_default", rebound={"recursion_limit": 25})
    case("limit_own", rebound={"recursion_limit": 7, "metadata": {"ls_integration": "mine"}})
    case("bind_default", middleware=[Bound()], subagents=[sub(middleware=[Bound()])])
    case("bind_disk", middleware=[Bound()], backend=FilesystemBackend(root_dir=tempfile.gettempdir(), virtual_mode=True))
    case("bind_fork", middleware=[Bound()], subagents=[sub(mode="fork", middleware=[Bound("Own")])])

    # The system prompt: every mix of a profile's base and suffix with the caller's prompt.
    blocks = [{"type": "text", "text": "User content.", "cache_control": {"type": "ephemeral"}}]
    users = {"none": None, "text": "User.", "empty": "", "blocks": SystemMessage(content=blocks), "message": SystemMessage(content="M")}
    for b, base in {"nobase": None, "emptybase": "", "base": "Base."}.items():
        for s, suffix in {"nosuffix": None, "emptysuffix": "", "suffix": "Suffix."}.items():
            for u, user in users.items():
                case(f"prompt_{b}_{s}_{u}", HarnessProfile(base_system_prompt=base, system_prompt_suffix=suffix), system_prompt=user)

    def running(cls, label, *args, **kwargs):
        """An instance of `cls` under the same class name, which notes that it is the one that ran."""

        def wrap_model_call(self, request, handler):
            RAN.append(label)
            return cls.wrap_model_call(self, request, handler)

        return type(label, (cls,), {"wrap_model_call": wrap_model_call, "name": property(lambda self: cls.name.fget(self))})(*args, **kwargs)

    def summarizer(label, name=None):
        def wrap_model_call(self, request, handler):
            RAN.append(label)
            return SummarizationMiddleware.wrap_model_call(self, request, handler)

        methods = {"wrap_model_call": wrap_model_call}
        if name:
            methods["name"] = property(lambda self: name)
        made = type(label, (SummarizationMiddleware,), methods)
        return made(model=Model(messages=iter([])), backend=StateBackend(), trigger=("tokens", 50_000))

    def delegate(to):
        call = {"name": "task", "args": {"description": "x", "subagent_type": to}, "id": "1"}
        return [AIMessage("", tool_calls=[call]), AIMessage("sub")]

    summ = "SummarizationMiddleware"
    no_gp = GeneralPurposeSubagentProfile(enabled=False)
    for to in ("general-purpose", "researcher"):
        case(f"summ_main_{to}", replies=delegate(to), middleware=[summarizer("MySumm", summ)], subagents=[sub()])
        case(f"summ_other_name_{to}", replies=delegate(to), middleware=[summarizer("CompactSumm")], subagents=[sub()])
    case("summ_spec", replies=delegate("researcher"), subagents=[sub(middleware=[summarizer("SpecSumm", summ)])])
    for label, gone in {"class": _DeepAgentsSummarizationMiddleware, "name": summ}.items():
        excluded = HarnessProfile(excluded_middleware=frozenset({gone}))
        case(f"x_summ_{label}_replaced", excluded, replies=delegate("general-purpose"), middleware=[summarizer("MySumm", summ)])
        case(f"x_summ_{label}_sub", excluded, subagents=[sub(model="prov:m")])
    case("x_excl_mixed", HarnessProfile(excluded_middleware=frozenset({Bound, "Other"})), middleware=[Bound(), mw("Other")])

    case("todo_gp_override", subagents=[{**sub(middleware=[TodoListMiddleware()]), "name": "general-purpose"}])
    case("todo_sub", subagents=[sub(middleware=[TodoListMiddleware()])])
    case("todo_main_not_sub", middleware=[TodoListMiddleware()], subagents=[sub()])
    case("x_extra_factory", HarnessProfile(extra_middleware=lambda: [TodoListMiddleware()]), subagents=[sub()])

    def skills_mw(*sources):
        return SkillsMiddleware(backend=StateBackend(), sources=list(sources))

    def fallback():
        return ModelFallbackMiddleware(Model(messages=iter([])))

    class PluginSkillsMiddleware(SkillsMiddleware):
        pass

    for mode in ({}, {"mode": "fork"}):
        label = mode.get("mode", "declared")
        for main_skills in (None, ["/main/"]):
            suffix = "with" if main_skills else "without"
            own = sub(middleware=[skills_mw("/skills/"), fallback()], **mode)
            case(f"skills_slot_{label}_{suffix}", skills=main_skills, subagents=[own])
        case(f"skills_two_{label}", subagents=[sub(middleware=[skills_mw("/first/"), skills_mw("/last/")], **mode)])
        plugin = PluginSkillsMiddleware(backend=StateBackend(), sources=["/plugins/"])
        case(f"skills_plugin_{label}", subagents=[sub(middleware=[plugin, fallback()], **mode)])
    case("skills_slot_spec_skills", subagents=[sub(skills=["/skills/"], middleware=[skills_mw("/own/"), mw("OwnMW")])])
    case("skills_main_without", middleware=[skills_mw("/skills/")], subagents=[sub()])
    case("x_extra_own_skills", HarnessProfile(extra_middleware=[mw("Extra")]),
         subagents=[sub(model="prov:m", middleware=[skills_mw("/skills/")])])
    case("search_fallback", middleware=[mw("ToolSearchMiddleware"), fallback()], skills=["/s/"])
    case("search_two", middleware=[mw("ToolSearchMiddleware")], skills=["/s/"],
         subagents=[sub(skills=["/s/"], middleware=[mw("ToolSearchMiddleware")])])
    case("state_schema_custom_only", state_schema=Extra)

    class Reads(AgentMiddleware):
        state_schema = Extra

        def before_agent(self, state, runtime):
            RAN.append(f"note={state.get('note')}")

    for to in ("general-purpose", "researcher"):
        case(f"state_schema_reaches_{to}", state_schema=Extra, replies=delegate(to), given={"note": "n"},
             middleware=[Reads()], subagents=[sub(middleware=[Reads()])])

    class Peeks(AgentMiddleware):
        """Declares no state of its own, so it sees `note` only if the subagent was built with the agent's schema."""

        def before_agent(self, state, runtime):
            RAN.append(f"peek={state.get('note')}")

    case("state_schema_compiles_sub", state_schema=Extra, replies=delegate("researcher"), given={"note": "n"},
         subagents=[sub(middleware=[Peeks()])])

    def marked(name, label):
        def wrap_model_call(self, request, handler):
            RAN.append(label)
            return handler(request)

        return type(name, (AgentMiddleware,), {"wrap_model_call": wrap_model_call})()

    for to in ("general-purpose", "researcher"):
        case(f"instance_skills_{to}", replies=delegate(to), skills=["/s/"], subagents=[sub(skills=["/s/"])],
             middleware=[marked("SkillsMiddleware", "parents")])
        case(f"instance_search_{to}", replies=delegate(to), skills=["/s/"], middleware=[marked("ToolSearchMiddleware", "parents")],
             subagents=[sub(skills=["/s/"], middleware=[marked("ToolSearchMiddleware", "own")])])
    case("instance_skills_fork", replies=delegate("researcher"), skills=["/main/"],
         subagents=[sub(mode="fork", middleware=[skills_mw("/fork/")])])

    def real_summarizer():
        return SummarizationMiddleware(model=Model(messages=iter([])), backend=StateBackend(), trigger=("tokens", 50_000))

    case("summ_instance", middleware=[real_summarizer()], subagents=[sub()])
    case("x_excl_summ_instance", HarnessProfile(excluded_middleware=frozenset({_DeepAgentsSummarizationMiddleware})),
         middleware=[real_summarizer()], subagents=[sub()])
    case("x_excl_tools_user", HarnessProfile(excluded_tools=frozenset({"look"})), tools=[look], subagents=[sub()])
    case("x_excl_tools_sub_mw", HarnessProfile(excluded_tools=frozenset({"write_file"}), general_purpose_subagent=no_gp),
         subagents=[sub(model="prov:m", middleware=[mw("CustomSubMW")])])

    # A subagent on another model takes that model's profile, not the agent's.
    mine = HarnessProfile(extra_middleware=[mw("ParentExtra")], excluded_tools=frozenset({"execute"}),
                          tool_description_overrides={"ls": "parent ls"})
    theirs = HarnessProfile(extra_middleware=[mw("ChildExtra")], excluded_tools=frozenset({"write_file"}),
                            tool_description_overrides={"ls": "child ls"})
    case("x_two_profiles", mine, others={"other:m": theirs}, replies=delegate("researcher"), subagents=[sub(model="other:m")])


def main(path):
    out = {}
    for name, (profile, kwargs, run) in CASES.items():
        SEEN.clear()
        BOUND.clear()
        RAN.clear()
        TOOLS.clear()
        original = dict(_HARNESS_PROFILES)
        model = Model(messages=iter([*run["replies"], AIMessage("ok")]))
        model.seen = []
        try:
            for key, other in run["others"].items():
                register_harness_profile(key, other)
            if profile is None:
                agent = create_deep_agent(model=model, name="main", **kwargs)
            else:
                register_harness_profile("prov:m", profile)
                params = lambda self, **_: {"ls_provider": "prov", "ls_model_name": "m"}  # noqa: E731
                with patch("deepagents.graph.resolve_model", return_value=model), patch.object(Model, "_get_ls_params", params):
                    agent = create_deep_agent(model="prov:m", name="main", **kwargs)
            if run["rebound"]:
                agent = agent.with_config(run["rebound"])
            record = {"stacks": sorted(SEEN, key=json.dumps), "bound": sorted(BOUND)}
            config = agent.config
            record["config"] = [config["recursion_limit"], dict(config["metadata"])]
            record["channels"] = sorted(k for k in ("files", "messages", "note") if k in agent.stream_channels)
            record["tools"] = sorted(agent.nodes["tools"].bound._tools_by_name)
            files = {"files": run["files"]} if run["files"] else {}
            given = {"messages": ["hi"], **files, **run["given"]}
            state = asyncio.run(agent.ainvoke(given)) if run["asynchronous"] else agent.invoke(given)
            record["files"] = sorted((path, data["content"]) for path, data in state.get("files", {}).items())
            # Every request: the agent's and its subagent's.
            record["system"] = model.seen
            record["offered"] = TOOLS
            record["ran"] = sorted(RAN)
        except Exception as error:  # noqa: BLE001  # The failure is what is compared.
            record = {"error": f"{type(error).__name__}: {str(error)[:300]}"}
        finally:
            _HARNESS_PROFILES.clear()
            _HARNESS_PROFILES.update(original)
        out[name] = record
    Path(path).write_text(json.dumps(out))


def compare():
    with tempfile.TemporaryDirectory() as directory:
        answers = []
        for label, package in (("upstream", UPSTREAM), ("blood", SHIM)):
            path = Path(directory) / f"{label}.json"
            env = {**os.environ, "PYTHONPATH": str(package), "ANTHROPIC_API_KEY": "fake", "OPENAI_API_KEY": "fake"}
            subprocess.run([sys.executable, "-W", "ignore", __file__, str(path)], env=env, check=True)
            answers.append(json.loads(path.read_text()))
    upstream, blood = answers
    failed = [name for name in upstream if "error" in upstream[name]]
    if failed:
        sys.exit(f"check_graph: upstream raised, so nothing is compared: {failed}")
    different = [name for name in upstream if upstream[name] != blood.get(name)]
    for name in different:
        print(f"{name}\n  upstream {upstream[name]}\n  blood    {blood.get(name)}")
    if different:
        sys.exit(f"check_graph: {len(different)} of {len(upstream)} cases differ")
    print(f"check_graph: {len(upstream)} cases agree")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        main(sys.argv[1])
    else:
        compare()
