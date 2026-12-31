"""Exercise callbacks over real RPC, independent of the upstream scoreboard."""

import asyncio
import operator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier
from typing import Annotated, NotRequired

import pytest
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import PrivateStateAttr
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import tool
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from deepagents._blood import NotPortedError
from deepagents.backends.state import StateBackend
from deepagents.graph import DeepAgentState, create_deep_agent
from deepagents.middleware.subagents import SubAgentMiddleware, create_sub_agent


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


def test_a_subagent_spec_waits_for_approval():
    spec = {
        "name": "s", "description": "d", "system_prompt": "p", "model": Model(), "tools": [identify],
        "interrupt_on": {"identify": True}, "state_schema": State,
    }
    asked = create_sub_agent(spec).invoke({"messages": ["hello"]})
    [question] = asked["__interrupt__"][0].value["action_requests"]
    assert question["name"] == "identify"
    assert not any(isinstance(m, ToolMessage) for m in asked["messages"])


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


@pytest.mark.parametrize("use_async", [False, True])
def test_subagents_and_forks(use_async):
    class Scripted(Model):
        def __init__(self, *replies):
            self.replies = list(replies)
            self.seen = []

        def invoke(self, messages):
            self.seen.append(messages)
            return self.replies.pop(0)

        def bind(self, **kwargs):
            return self

    def stand_ins():
        names = [
            "SummarizationMiddleware",
            "AnthropicPromptCachingMiddleware", "BedrockPromptCachingMiddleware",
            "FireworksPromptCachingMiddleware", "OpenAIPromptCachingMiddleware",
            "UnsupportedContentMiddleware", "ModelRefusalMiddleware",
        ]
        return [type(name, (AgentMiddleware,), {})() for name in names]

    def delegate(call_id, to):
        args = {"description": f"job {call_id}", "subagent_type": to}
        return {"name": "task", "args": args, "id": call_id, "type": "tool_call"}

    parent = Scripted(AIMessage(content="", tool_calls=[delegate("a", "plain"), delegate("b", "forked")]), AIMessage(content="over"))
    plain = Scripted(AIMessage(content="plain done"))
    forked = Scripted(AIMessage(content="", tool_calls=[delegate("c", "plain")]), AIMessage(content="fork done"))
    agent = create_deep_agent(
        model=parent,
        system_prompt="P",
        middleware=stand_ins(),
        subagents=[
            {"name": "plain", "description": "d", "model": plain, "middleware": stand_ins()},
            {"name": "forked", "description": "d", "model": forked, "mode": "fork", "system_prompt": "EXTRA", "middleware": stand_ins()},
        ],
    )
    inputs = {"messages": ["go"]}
    result = asyncio.run(agent.ainvoke(inputs)) if use_async else agent.invoke(inputs)

    assert [m.content for m in result["messages"] if m.type == "tool"] == ["plain done", "fork done"]
    assert [m.content for m in plain.seen[0]] == ["job a"]
    assert [m.content for m in forked.seen[0][:-1]] == ["P", "go"]
    assert forked.seen[0][-1].content.endswith("EXTRA\n\njob b")
    assert "cannot delegate" in forked.seen[1][-1].content


@pytest.mark.parametrize("supplied", [False, True], ids=["default", "caller-middleware"])
@pytest.mark.parametrize("from_schema", [False, True], ids=["middleware-schema", "state-schema"])
def test_private_state_stays_with_the_parent(supplied, from_schema):
    class Private(DeepAgentState):
        secret: NotRequired[Annotated[str, PrivateStateAttr]]

    seen = {}

    class Keeper(AgentMiddleware):
        state_schema = Private if not from_schema else AgentState

        def before_agent(self, state, runtime):
            return {"secret": "PARENT"}

        def after_agent(self, state, runtime):
            seen["parent"] = state["secret"]

    def child(state):
        seen["child"] = state.get("secret")
        return {"messages": [AIMessage(content="done")], "secret": "CHILD"}

    class Parent(Model):
        def invoke(self, messages):
            if isinstance(messages[-1], ToolMessage):
                return AIMessage(content="over")
            args = {"description": "job", "subagent_type": "child"}
            return AIMessage(content="", tool_calls=[{"name": "task", "args": args, "id": "1", "type": "tool_call"}])

    subagents = [{"name": "child", "description": "d", "runnable": RunnableLambda(child)}]
    names = [
        "SummarizationMiddleware", "AnthropicPromptCachingMiddleware",
        "BedrockPromptCachingMiddleware", "FireworksPromptCachingMiddleware", "OpenAIPromptCachingMiddleware",
        "UnsupportedContentMiddleware", "ModelRefusalMiddleware",
    ]
    middleware = [*(type(name, (AgentMiddleware,), {})() for name in names), Keeper()]
    if supplied:
        middleware.append(SubAgentMiddleware(backend=StateBackend(), subagents=subagents))
    agent = create_deep_agent(
        model=Parent(), middleware=middleware, subagents=subagents, state_schema=Private if from_schema else None
    )
    agent.invoke({"messages": ["go"]})

    assert seen == {"child": None, "parent": "PARENT"}


def test_fork_of_a_system_message_keeps_the_parents_tool_order():
    class Recording(Model):
        def __init__(self, *replies):
            self.replies = list(replies)
            self.seen, self.tools = [], []

        def bind_tools(self, tools, **kwargs):
            self.tools.append([tool.name for tool in tools])
            return self

        def invoke(self, messages):
            self.seen.append(messages)
            return self.replies.pop(0)

    def read_note() -> str:
        """Read the note."""
        return "note"

    def lookup() -> str:
        """Look it up."""
        return "found"

    files = type("FilesystemMiddleware", (AgentMiddleware,), {"tools": [tool(read_note)]})()
    extra = type("Extra", (AgentMiddleware,), {"tools": [tool(lookup)]})()
    names = [
        "SummarizationMiddleware", "AnthropicPromptCachingMiddleware", "BedrockPromptCachingMiddleware",
        "FireworksPromptCachingMiddleware", "OpenAIPromptCachingMiddleware",
        "UnsupportedContentMiddleware", "ModelRefusalMiddleware",
    ]
    args = {"description": "job", "subagent_type": "worker"}
    parent = Recording(AIMessage(content="", tool_calls=[{"name": "task", "args": args, "id": "1", "type": "tool_call"}]), AIMessage(content="over"))
    worker = Recording(AIMessage(content="done"))
    agent = create_deep_agent(
        model=parent,
        system_prompt=SystemMessage(content="SYS"),
        middleware=[files, extra, *(type(name, (AgentMiddleware,), {})() for name in names)],
        subagents=[{"name": "worker", "description": "d", "model": worker, "mode": "fork"}],
    )
    agent.invoke({"messages": ["go"]})

    assert worker.seen[0][0].content == "SYS"
    assert worker.tools[0] == parent.tools[0] == ["read_note", "task", "lookup"]


def test_unknown_task_description_field_is_a_plain_key_error():
    spec = {"name": "child", "description": "d", "runnable": RunnableLambda(lambda state: state)}
    with pytest.raises(KeyError) as error:
        SubAgentMiddleware(backend=StateBackend(), subagents=[spec], task_description="{foo} {available_agents}")
    assert error.value.args == ("foo",)
