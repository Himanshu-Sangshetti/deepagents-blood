"""A thread saved by main, before Blood kept LangGraph's own checkpoints, continued on this Blood."""

from __future__ import annotations

from typing import Any

from deepagents._agent import Session
from langgraph.checkpoint.base import BaseCheckpointSaver


class WholeNumbers(BaseCheckpointSaver):
    """A saver that counts in whole numbers, as the base class does by default."""

    def get_next_version(self, current: Any, channel: Any = None) -> Any:
        return BaseCheckpointSaver.get_next_version(self, current, channel)


def test_text_versions_from_main_are_counted_as_whole_numbers() -> None:
    session = Session.__new__(Session)
    session.saver = WholeNumbers()
    checkpoint = {
        "channel_versions": {
            "messages": "00000000000000000000000000000002.01960000-0000-7000-8000-000000000000",
            "files": "00000000000000000000000000000001.01960000-0000-7000-8000-000000000001",
        },
        "versions_seen": {"model": {"messages": "00000000000000000000000000000002.01960000-0000-7000-8000-000000000000"}},
    }
    assert Session.next_version(session, checkpoint) == 3
    assert checkpoint["channel_versions"] == {"messages": 2, "files": 1}
    assert checkpoint["versions_seen"] == {"model": {"messages": 2}}


def test_whole_numbers_stay_as_they_are() -> None:
    session = Session.__new__(Session)
    session.saver = WholeNumbers()
    checkpoint = {"channel_versions": {"messages": 7}}
    assert Session.next_version(session, checkpoint) == 8
    assert checkpoint["channel_versions"] == {"messages": 7}
