"""Exercise callbacks over real RPC, independent of the upstream scoreboard."""

import asyncio
import operator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier
from typing import Annotated, NotRequired

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from deepagents._blood import NotPortedError
from deepagents.graph import DeepAgentState, create_deep_agent


@dataclass
class Context:
    user: str


class State(DeepAgentState):
    seen: NotRequired[Annotated[list[str], operator.add]]


class Hooks(AgentMiddleware):
    def before_agent(self, state, *, runtime):
        assert state["seen"] == []
        return {"seen": [runtime.context.user]}

    def before_model(self, state):
        assert state["seen"]

    async def abefore_model(self, state):
        assert state["seen"]


def identify(runtime: ToolRuntime[Context]) -> Command:
    """Return the caller's identity."""
    who = runtime.config["configurable"]["who"]
    message = ToolMessage(content=who, tool_call_id=runtime.tool_call_id)
    return Command(update={"seen": [runtime.context.user, who], "messages": [message]})


class Model:
    def bind_tools(self, tools, **kwargs):
        return self

    def invoke(self, messages):
        if isinstance(messages[-1], ToolMessage):
            return AIMessage(content="done")
        return AIMessage(content="", tool_calls=[{"name": "identify", "id": "1", "args": {}}])

    async def ainvoke(self, messages):
        return self.invoke(messages)


def agent_with_replacements(model):
    names = [
        "FilesystemMiddleware", "SubAgentMiddleware", "SummarizationMiddleware",
        "AnthropicPromptCachingMiddleware", "BedrockPromptCachingMiddleware",
        "FireworksPromptCachingMiddleware", "OpenAIPromptCachingMiddleware",
        "UnsupportedContentMiddleware", "ModelRefusalMiddleware",
    ]
    replacements = [type(name, (AgentMiddleware,), {})() for name in names]
    return create_deep_agent(
        model=model, tools=[identify], middleware=[*replacements, Hooks()], state_schema=State, context_schema=Context
    )


def test_missing_defaults_block_invocation():
    with pytest.raises(NotPortedError, match="FilesystemMiddleware"):
        create_deep_agent(model=Model()).invoke({"messages": ["hello"]})


def test_recursion_error():
    with pytest.raises(GraphRecursionError):
        agent_with_replacements(Model()).invoke({"messages": ["hello"]}, {"recursion_limit": 1}, context=Context("bob"))


def test_threads():
    barrier = Barrier(2, timeout=10)

    class Synchronized(Model):
        def invoke(self, messages):
            barrier.wait()
            return super().invoke(messages)

    agent = agent_with_replacements(Synchronized())
    kept = len(agent.wire.host._objects)

    def run(who):
        result = agent.invoke({"messages": ["hello"]}, {"configurable": {"who": who}}, context=Context(who))
        return result["seen"]

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(run, ["one", "two"])) == [["one"] * 3, ["two"] * 3]
    assert len(agent.wire.host._objects) == kept


@pytest.mark.asyncio
async def test_tasks():
    barrier = asyncio.Barrier(2)

    class Synchronized(Model):
        async def ainvoke(self, messages):
            await asyncio.wait_for(barrier.wait(), timeout=10)
            return self.invoke(messages)

    agent = agent_with_replacements(Synchronized())
    kept = len(agent.wire.host._objects)

    async def run(who):
        result = await agent.ainvoke({"messages": ["hello"]}, {"configurable": {"who": who}}, context={"user": who})
        return result["seen"]

    assert await asyncio.gather(run("one"), run("two")) == [["one"] * 3, ["two"] * 3]
    assert len(agent.wire.host._objects) == kept
