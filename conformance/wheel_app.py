#!/usr/bin/env python3
"""An application written against upstream's `deepagents`, run on whichever one is installed.

It talks to the fake model only, and prints what it saw and what the model was sent as JSON. conformance/check_wheel.py
runs it on an installed wheel and on upstream, and compares.
"""

import asyncio
import json
import sys
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.append(str(Path(__file__).resolve().parent / "fake_model"))

import server  # noqa: E402
from deepagents import FilesystemPermission, SubAgent, create_deep_agent  # noqa: E402
from deepagents.backends import FilesystemBackend  # noqa: E402
from langchain_core.tools import tool  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.types import Command  # noqa: E402

SCRIPT = {
    "release the notes": [
        [("write_file", {"file_path": "/notes.txt", "content": "draft of the notes\n"})],
        [("lookup_owner", {"component": "billing"})],
        [("task", {"description": "look around the workspace", "subagent_type": "researcher"})],
        [("write_file", {"file_path": "/secrets/key.txt", "content": "no"})],
        [("edit_file", {"file_path": "/notes.txt", "old_string": "draft", "new_string": "final"})],
        [("read_file", {"file_path": "/notes.txt"}), ("grep", {"pattern": "final"})],
        "The notes are released.",
    ],
    "look around the workspace": [[("ls", {"path": "/"})], "One file of notes."],
    "say hello": ["Hello."],
}


@tool
def lookup_owner(component: str) -> str:
    """Who owns a component."""
    return f"{component} is owned by the payments team"


def seen(messages: list) -> list:
    return [[m.type, m.text, getattr(m, "tool_calls", None), getattr(m, "status", None)] for m in messages]


def agent(model: ChatOpenAI, root: str):
    researcher: SubAgent = {"name": "researcher", "description": "Reads files.", "system_prompt": "You read files."}
    return create_deep_agent(
        model=model,
        tools=[lookup_owner],
        system_prompt="You keep the release notes.",
        subagents=[researcher],
        backend=FilesystemBackend(root_dir=root, virtual_mode=True),
        permissions=[FilesystemPermission(operations=["write"], paths=["/secrets/**"], mode="deny")],
        interrupt_on={"edit_file": True},
        checkpointer=InMemorySaver(),
    )


def main() -> None:
    fake = server.start(script=SCRIPT)
    model = ChatOpenAI(model="gpt-4.1", base_url=fake.url, api_key="fake", max_retries=0)
    with tempfile.TemporaryDirectory() as root:
        config = {"configurable": {"thread_id": "1"}}
        first = agent(model, root)
        state = first.invoke({"messages": [{"role": "user", "content": "release the notes"}]}, config)
        asked = [interrupt.value for interrupt in state["__interrupt__"]]
        done = first.invoke(Command(resume={"decisions": [{"type": "approve"}]}), config)
        other = agent(model, root)
        greeting = {"messages": [{"role": "user", "content": "say hello"}]}
        updates = [sorted(step) for step in other.stream(greeting, {"configurable": {"thread_id": "2"}}, stream_mode="updates")]
        awaited = asyncio.run(other.ainvoke(greeting, {"configurable": {"thread_id": "3"}}))
        files = {path.relative_to(root).as_posix(): path.read_text() for path in sorted(Path(root).rglob("*")) if path.is_file()}
    fake.shutdown()
    out = {
        "asked": asked,
        "messages": seen(done["messages"]),
        "updates": updates,
        "awaited": seen(awaited["messages"]),
        "files": files,
        "requests": [entry["request"] for entry in fake.log],
    }
    assert out["files"] == {"notes.txt": "final of the notes\n"}, out["files"]
    assert out["messages"][-1][1] == "The notes are released.", out["messages"][-1]
    print(json.dumps(out, sort_keys=True))


if __name__ == "__main__":
    main()
