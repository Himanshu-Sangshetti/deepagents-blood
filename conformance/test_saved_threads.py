"""A thread saved by main, before Blood kept LangGraph's own checkpoints, continued on this Blood."""

from __future__ import annotations

from typing import NotRequired

import pytest
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Interrupt
from test_checkpoints import T1, calls, model

from deepagents import create_deep_agent


class Notes(AgentState):
    log: NotRequired[list]


class Ledger(AgentMiddleware):
    state_schema = Notes


class WholeNumbers(InMemorySaver):
    get_next_version = BaseCheckpointSaver.get_next_version


def saved(paused=False):
    """The last checkpoint and pending writes from main 9d1fe7c, stored as separate versioned blobs."""
    saver = WholeNumbers()
    point = "01a2cc63-c697-7533-aa51-a96c6d240832" if paused else "01a2cc63-c682-7292-af75-d5df2c758567"
    node = "model" if paused else "_ParentNotifierMiddleware.after_agent"
    reply = calls(("write_file", {"file_path": "/gone", "content": "gone"}), ("quiz", {})) if paused else AIMessage("done 0")
    values = {"messages": [HumanMessage("first"), reply], "files": {}, "log": ["hi"]}
    versions = {
        "messages": f"{4:032}.{point}",
        "files": f"{1:032}.01a2cc63-c693-7b1d-8ab4-39f3ea33ef84",
        "log": f"{2:032}.01a2cc63-c693-7b1d-8ab4-39f3ea33ef85",
    }
    if paused:
        values["branch:to:tools"] = None
        versions["branch:to:tools"] = point
    checkpoint = {
        "v": 4, "id": point, "ts": "2026-12-31T13:57:00.695712596Z", "channel_values": values,
        "channel_versions": versions, "versions_seen": {node: {f"branch:to:{node}": point}}, "updated_channels": None,
    }
    config = saver.put({"configurable": {"thread_id": "t1", "checkpoint_ns": ""}}, checkpoint,
                       {"source": "loop", "step": 2 if paused else 3, "parents": {}}, versions)
    if paused:
        writes = [
            ("messages", [ToolMessage("Updated file /gone", name="write_file", tool_call_id="c0")]),
            ("files", {"/gone": {"content": "gone", "encoding": "utf-8"}}),
        ]
        saver.put_writes(config, writes, "8bca3067-b141-0993-adf3-d8e76d28e191")
        saver.put_writes(config, [("__interrupt__", [Interrupt(value="why", id="d44e8dc12207fefc75bb003aae220bfa")])],
                         "cffbf4fb-9737-5e6b-7944-0b6376bca39d")
    return saver, config


def graph(saver):
    return create_deep_agent(model=model(), middleware=[Ledger()], checkpointer=saver)


def test_text_versions_from_main_are_counted_as_whole_numbers() -> None:
    saver, original = saved()
    graph(saver).invoke({"messages": "second"}, T1)
    assert graph(saver).get_state(T1).values["log"] == ["hi"]
    assert graph(saver).invoke({"messages": "third"}, T1)["log"] == ["hi"]
    checkpoint = saver.get_tuple(T1).checkpoint
    assert all(type(v) is int for v in checkpoint["channel_versions"].values())
    assert all(type(v) is int for seen in checkpoint["versions_seen"].values() for v in seen.values())
    assert graph(saver).get_state(original).values["log"] == ["hi"]


def test_whole_numbers_stay_as_they_are() -> None:
    saver, original = saved()
    first = graph(saver).update_state(original, {"log": ["first"]}, as_node="model")
    second = graph(saver).update_state(original, {"log": ["second"]}, as_node="model")
    third = graph(saver).update_state(first, {"log": ["third"]}, as_node="model")
    for config, text in [(original, "hi"), (first, "first"), (second, "second"), (third, "third")]:
        assert graph(saver).get_state(config).values["log"] == [text]
    assert [saver.get_tuple(c).checkpoint["channel_versions"]["log"] for c in (first, second, third)] == [1, 2, 3]


@pytest.mark.parametrize("action", ["invoke", "update_state"])
def test_abandoning_paused_calls_does_not_replay_their_file_writes(action):
    saver, _ = saved(paused=True)
    assert "/gone" in graph(saver).get_state(T1).values["files"]
    if action == "invoke":
        graph(saver).invoke({"messages": "new"}, T1)
    else:
        graph(saver).update_state(T1, {"messages": "new"})
    state = graph(saver).get_state(T1)
    assert state.values["log"] == ["hi"]
    assert state.values["files"] == {}
