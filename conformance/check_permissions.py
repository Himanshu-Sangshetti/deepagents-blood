"""Compare `create_deep_agent(permissions=...)` with upstream on whole runs of a scripted model.

The child process runs once against upstream and once against the Blood shim; the parent asserts they answer
identically. No network calls.

    .venv/bin/python conformance/check_permissions.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parent / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"

CALLS = [
    ("ls", {"path": "/"}),
    ("ls", {"path": "/secrets"}),
    ("read_file", {"file_path": "/secrets/key.txt"}),
    ("read_file", {"file_path": "/open/a.txt"}),
    ("write_file", {"file_path": "/secrets/new.txt", "content": "x"}),
    ("write_file", {"file_path": "/review/new.txt", "content": "x"}),
    ("edit_file", {"file_path": "/open/a.txt", "old_string": "alpha", "new_string": "beta"}),
    ("delete", {"file_path": "/secrets"}),
    ("glob", {"pattern": "**/*.txt", "path": "/"}),
    ("grep", {"pattern": "a", "path": "/", "output_mode": "content"}),
]
FILES = {"/secrets/key.txt": "alpha secret", "/open/a.txt": "alpha", "/review/r.txt": "alpha review"}


def scripted(turns: list[Any], systems: list[str] | None = None) -> Any:
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    class Model(GenericFakeChatModel):
        def bind_tools(self, tools: Any, **_kwargs: Any) -> Any:
            return self

        def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            if systems is not None and messages[0].type == "system":
                systems.append(messages[0].text)
            return super()._generate(messages, *args, **kwargs)

    return Model(messages=iter(turns))


def call(name: str, args: dict[str, Any], at: str) -> Any:
    from langchain_core.messages import AIMessage

    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": at}])


def rules(mode: str) -> list[Any]:
    from deepagents.middleware.filesystem import FilesystemPermission

    return [
        FilesystemPermission(operations=["read", "write"], paths=["/secrets", "/secrets/**"], mode="deny"),
        FilesystemPermission(operations=["write"], paths=["/review/**"], mode=mode),
    ]


def state_files() -> dict[str, Any]:
    return {path: {"content": text, "encoding": "utf-8", "created_at": "2026-01-01", "modified_at": "2026-01-01"} for path, text in FILES.items()}


def shown(result: dict[str, Any]) -> list[Any]:
    out: list[Any] = [[m.type, m.content, getattr(m, "status", None)] for m in result["messages"] if m.type in ("tool", "ai")]
    out.append(sorted(result.get("files", {})))
    for interrupt in result.get("__interrupt__", []):
        out.append(interrupt.value)
    return out


def run(turns: list[Any], **options: Any) -> list[Any]:
    from deepagents.graph import create_deep_agent
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    agent = create_deep_agent(model=scripted([*turns, *[AIMessage(content="done") for _ in range(3)]]), checkpointer=InMemorySaver(), **options)
    config = {"configurable": {"thread_id": "t"}}
    try:
        result = agent.invoke({"messages": [("user", "go")], "files": state_files()}, config)
        seen = shown(result)
        if result.get("__interrupt__"):
            seen.append(shown(agent.invoke(Command(resume={"decisions": [{"type": "approve"}]}), config)))
        return seen
    except Exception as error:  # noqa: BLE001  # The error is what is compared.
        return [type(error).__name__, str(error)]


NOTHING = ["/nothing/**"]
SKILL = "---\nname: {name}\ndescription: does {name}\n---\n# {name}\n"


def unrelated() -> list[Any]:
    from deepagents.middleware.filesystem import FilesystemPermission

    return [FilesystemPermission(operations=["write"], paths=NOTHING, mode="deny")]


def ordinary(*, is_async: bool, **options: Any) -> list[Any]:
    """Eviction and skills, which rules that match nothing must leave as they are."""
    from deepagents.graph import create_deep_agent
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool

    @tool
    def big() -> str:
        """Returns a lot."""
        return "h" * 200_000

    turns = options.pop("turns")
    systems: list[str] = []
    model = scripted([*turns, *[AIMessage(content="done") for _ in range(3)]], systems)
    agent = create_deep_agent(model=model, tools=[big], **options)
    files = state_files()
    for name in ("open", "private"):
        files[f"/skills/{name}/SKILL.md"] = {**files["/open/a.txt"], "content": SKILL.format(name=name)}
    graph_input = {"messages": [("user", "go")], "files": files}
    try:
        result = asyncio.run(agent.ainvoke(graph_input)) if is_async else agent.invoke(graph_input)
    except Exception as error:  # noqa: BLE001  # The error is what is compared.
        return [type(error).__name__, str(error)]
    stored = {path: len(data["content"]) for path, data in result["files"].items()}
    return [shown(result), sorted(stored.items()), systems]


def ordinary_runs() -> list[Any]:
    out = []
    huge = call("big", {}, "h1")
    delegate = call("task", {"description": "go", "subagent_type": "helper"}, "t1")
    helper = {"name": "helper", "description": "helps", "system_prompt": "help"}
    for is_async in (False, True):
        out.append(["evict", is_async, ordinary(is_async=is_async, turns=[huge], permissions=unrelated())])
        out.append(["skills", is_async, ordinary(is_async=is_async, turns=[], skills=["/skills/"], permissions=unrelated())])
        only = {**helper, "permissions": unrelated()}
        out.append(["sub-skills", is_async, ordinary(is_async=is_async, turns=[delegate], skills=["/skills/"], subagents=[only])])
        for spec, options in ((helper, {"permissions": unrelated()}), (only, {}), ({**helper, "mode": "fork"}, {"permissions": unrelated()})):
            turns = [delegate, huge]
            out.append(["sub-evict", is_async, spec.get("mode"), ordinary(is_async=is_async, turns=turns, subagents=[spec], **options)])
        out.append(["gp-evict", is_async, ordinary(is_async=is_async, turns=[call("task", {"description": "go", "subagent_type": "general-purpose"}, "g1"), huge], permissions=unrelated())])
    return out


def outputs() -> list[Any]:
    out = ordinary_runs()
    for mode in ("deny", "interrupt", "allow"):
        for i, (name, args) in enumerate(CALLS):
            out.append([mode, name, args, run([call(name, args, f"c{i}")], permissions=rules(mode))])
    # Subagents: the parent's rules, their own, and a `write` approval asked inside one.
    delegate = call("task", {"description": "go", "subagent_type": "helper"}, "t1")
    for own in (None, [], "interrupt"):
        for i, (name, args) in enumerate(CALLS):
            spec: dict[str, Any] = {"name": "helper", "description": "helps", "system_prompt": "help"}
            if own is not None:
                spec["permissions"] = rules("interrupt") if own else []
            turns = [delegate, call(name, args, f"s{i}")]
            out.append(["sub", own, name, run(turns, permissions=rules("deny"), subagents=[spec])])
    out.append(["only-sub", run([delegate, call(*CALLS[2], "o1")], subagents=[{**spec, "permissions": rules("deny")}])])
    out.append(["user-wins", run([call(*CALLS[5], "u1")], permissions=rules("interrupt"), interrupt_on={"write_file": False})])
    return out


def child(path: Path) -> list[Any]:
    env = {**os.environ, "PYTHONPATH": str(path)}
    done = subprocess.run([sys.executable, __file__, "--child"], env=env, capture_output=True, text=True, check=False)
    if done.returncode:
        raise SystemExit(done.stderr[-4000:])
    return json.loads(done.stdout)


def main() -> None:
    if "--child" in sys.argv:
        print(json.dumps(outputs(), default=repr))
        return
    upstream, blood = child(UPSTREAM), child(SHIM)
    differ = [(u, b) for u, b in zip(upstream, blood, strict=True) if u != b]
    for u, b in differ[:5]:
        print("upstream:", json.dumps(u)[:900], "\nblood:   ", json.dumps(b)[:900])
    if differ:
        raise SystemExit(f"{len(differ)} of {len(upstream)} permission runs differ")
    print(f"permissions: {len(upstream)} runs match upstream")


if __name__ == "__main__":
    main()
