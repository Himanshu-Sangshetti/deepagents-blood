"""What upstream's own tests do not reach of summarization in a whole agent. Holds for upstream and for the shim."""

from __future__ import annotations

from typing import Any

import pytest
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain.tools import ToolRuntime
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.runtime import Runtime
from langgraph.types import Command

from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from deepagents.middleware.summarization import SummarizationMiddleware, SummarizationToolMiddleware


class Model(FakeListChatModel):
    seen: list[tuple[int, str, dict[str, Any]]] = []

    def _call(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> str:
        self.seen.append((len(messages), str(messages[-1].content), dict(run_manager.metadata or {})))
        return "done"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Model:
        return self


@pytest.mark.parametrize("limit", [12_000, 14_000])
def test_a_history_over_the_input_budget_is_summarized_by_a_call_of_its_own(limit: int) -> None:
    model = Model(responses=["unused"], profile={"max_input_tokens": limit}, seen=[])
    history = [HumanMessage(content=str(i) * 10_000, id=f"h{i}") for i in range(4)]

    result = create_deep_agent(model=model).invoke({"messages": history})

    sent, prompt, metadata = model.seen[0]
    assert sent == 1
    assert "Pause the task" not in prompt
    assert metadata["lc_source"] == "summarization"
    assert "lc_internal_call" in metadata
    assert "lc_source" not in model.seen[-1][2]
    assert [path for path in result["files"] if path.startswith("/conversation_history/session_")]


def test_a_backend_that_is_not_composite_keeps_history_at_the_root() -> None:
    class Backend:
        artifacts_root = "/elsewhere"

    middleware = SummarizationMiddleware(model=Model(responses=["x"]), backend=Backend())

    assert middleware._history_path_prefix == "/conversation_history"


def test_a_replaced_partition_is_the_one_used() -> None:
    calls: list[int] = []

    class Partitioned(SummarizationMiddleware):
        def _partition_messages(self, messages: list[Any], cutoff_index: int) -> tuple[list[Any], list[Any]]:
            calls.append(cutoff_index)
            return super()._partition_messages(messages, cutoff_index)

    model = Model(responses=["x"], seen=[])
    custom = Partitioned(model=model, backend=_Accepting(), trigger=("messages", 3), keep=("messages", 1))
    create_deep_agent(model=model, middleware=[custom]).invoke(
        {"messages": [HumanMessage(content=str(i), id=f"h{i}") for i in range(4)]}
    )

    assert calls == [3]


class Compacting(Model):
    """Calls the compact tool in its first turn."""

    def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        text = self._call(messages, stop, run_manager)
        turns = sum(1 for _, last, metadata in self.seen if "lc_source" not in metadata)
        calls = [{"name": "compact_conversation", "id": "cc", "args": {}}] if turns == 1 and "lc_source" not in self.seen[-1][2] else []
        return ChatResult(generations=[ChatGeneration(message=AIMessage(text, tool_calls=calls))])


def _history() -> list[HumanMessage]:
    return [HumanMessage(content=f"m{i} " + "word " * 4000, id=f"h{i}") for i in range(6)]


def test_an_explicit_state_backend_keeps_the_history_in_the_state() -> None:
    model = Model(responses=["x"], profile={"max_input_tokens": 100_000}, seen=[])
    middleware = SummarizationMiddleware(model=model, backend=StateBackend(), trigger=("messages", 4), keep=("messages", 2))

    result = create_deep_agent(model=model, middleware=[middleware]).invoke({"messages": _history()})

    assert any("m0 " in file["content"] for file in result["files"].values())


def test_the_compact_tool_runs_in_a_deep_agent() -> None:
    model = Compacting(responses=["x"], profile={"max_input_tokens": 40_000}, seen=[])
    tool = SummarizationToolMiddleware(
        SummarizationMiddleware(model=model, backend=StateBackend(), trigger=("messages", 5), keep=("messages", 2))
    )

    result = create_deep_agent(model=model, middleware=[tool]).invoke({"messages": _history()})

    assert [m.content for m in result["messages"] if m.type == "tool"][0].startswith("Conversation compacted.")
    assert any("m0 " in file["content"] for file in result["files"].values())


def test_a_lone_surrogate_does_not_stop_summarization() -> None:
    model = Model(responses=["x"], seen=[])
    middleware = SummarizationMiddleware(model=model, backend=_Accepting(), trigger=("messages", 2), keep=("messages", 1))
    history = [HumanMessage(content="\ud800 lone", id="s"), *_history()[:2]]
    request = ModelRequest(model=model, messages=history, tools=[], state={"messages": history}, runtime=Runtime())

    response = middleware.wrap_model_call(request, lambda _: ModelResponse(result=[AIMessage(content="reply")]))

    assert response.command.update["_summarization_event"]["file_path"] is not None


@pytest.mark.parametrize("returns", ["a message", "files of its own"])
def test_a_tool_keeps_what_it_wrote_beside_what_it_returns(returns: str) -> None:
    @tool
    def saver(runtime: ToolRuntime) -> Any:
        """Save."""
        StateBackend().write("/written.txt", "w")
        if returns == "a message":
            return "ok"
        messages = [ToolMessage("ok", tool_call_id=runtime.tool_call_id)]
        return Command(update={"files": {"/returned.txt": {"content": "r", "encoding": "utf-8"}}, "messages": messages})

    model = Scripted(responses=["x"], script=[_call("saver")], seen=[])

    result = create_deep_agent(model=model, tools=[saver]).invoke({"messages": ["hi"]})

    expected = {"/written.txt"} | ({"/returned.txt"} if returns != "a message" else set())
    assert set(result["files"]) == expected


@pytest.mark.parametrize("own_model", [True, False])
def test_a_subagent_summarizes_by_its_model_s_window(own_model: bool) -> None:  # noqa: FBT001
    @tool
    def big() -> str:
        """Answer at length."""
        return "word " * 5000

    profile = {"max_input_tokens": 30_000}
    calls = [_call("big", f"b{i}") for i in range(7)]
    spec: dict[str, Any] = {"name": "w", "description": "d", "system_prompt": "p", "tools": [big]}
    task = _call("task", "t", description="go", subagent_type="w")
    if own_model:
        sub = Scripted(responses=["x"], script=calls, seen=[], profile=profile)
        spec["model"] = sub
        main = Scripted(responses=["x"], script=[task], seen=[], profile={"max_input_tokens": 1_000_000})
    else:
        main = sub = Scripted(responses=["x"], script=[task, *calls], seen=[], profile=profile)

    create_deep_agent(model=main, subagents=[spec]).invoke({"messages": ["hi"]})

    assert [1 for _, _, metadata in sub.seen if metadata.get("lc_source") == "summarization"]
    assert max(sent for sent, _, _ in sub.seen) <= 11


class Scripted(Model):
    """Answers its turns from `script`, then plainly."""

    script: list[Any]

    def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        text = self._call(messages, stop, run_manager)
        answer = AIMessage(text)
        if "lc_source" not in self.seen[-1][2] and self.script:
            answer = self.script.pop(0)
        return ChatResult(generations=[ChatGeneration(message=answer)])


def _call(name: str, call_id: str = "c", **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "id": call_id, "args": args}])


class _Accepting:
    def download_files(self, paths: list[str]) -> list[Any]:
        from deepagents.backends.protocol import FileDownloadResponse

        return [FileDownloadResponse(path=p, content=None, error="file_not_found") for p in paths]

    def write(self, path: str, content: str) -> Any:
        from deepagents.backends.protocol import WriteResult

        return WriteResult(path=path)
