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
BOUND: list[str] = []
TOOLS: list[Any] = []
CASES: dict[str, Any] = {}
SKILL = "---\nname: s-one\ndescription: Does one.\n---\nbody\n"

warnings.filterwarnings("ignore")

if len(sys.argv) > 1:
    from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware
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
            self.seen.append([m.text for m in messages if isinstance(m, SystemMessage)])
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

    def case(name, profile=None, *, replies=(), files=None, rebound=None, asynchronous=False, **kwargs):
        CASES[name] = (profile, kwargs, {"replies": replies, "files": files, "rebound": rebound, "asynchronous": asynchronous})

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


def main(path):
    out = {}
    for name, (profile, kwargs, run) in CASES.items():
        SEEN.clear()
        BOUND.clear()
        TOOLS.clear()
        original = dict(_HARNESS_PROFILES)
        model = Model(messages=iter([*run["replies"], AIMessage("ok")]))
        model.seen = []
        try:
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
            given = {"messages": ["hi"], **files}
            state = asyncio.run(agent.ainvoke(given)) if run["asynchronous"] else agent.invoke(given)
            record["files"] = sorted((path, data["content"]) for path, data in state.get("files", {}).items())
            # Every request: the agent's and its subagent's.
            record["system"] = model.seen
            record["offered"] = TOOLS[:1]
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
