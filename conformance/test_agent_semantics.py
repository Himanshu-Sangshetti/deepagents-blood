"""What a deep agent's runtime does with one turn, checked the same way on both implementations.

Nothing here names the shim, so the file also runs against upstream, which is where every expectation comes from:

    PYTHONPATH=conformance/shim .venv/bin/python -m pytest conformance/test_agent_semantics.py
    PYTHONPATH=.upstream/repo/libs/deepagents .venv/bin/python -m pytest conformance/test_agent_semantics.py
"""

import asyncio
import datetime
import math
import operator
import threading
import time
from collections.abc import Mapping, MutableSequence, Sequence
from typing import Annotated, Any, NotRequired

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import OmitFromSchema, PrivateStateAttr
from langchain.tools import InjectedState, InjectedStore, ToolRuntime
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.channels.delta import DeltaChannel
from langgraph.channels.ephemeral_value import EphemeralValue
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.errors import EmptyInputError, GraphRecursionError, InvalidUpdateError
from langgraph.graph.message import _messages_delta_reducer, add_messages
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, Overwrite

from deepagents import GeneralPurposeSubagentProfile, HarnessProfile, register_harness_profile
from deepagents.backends.state import StateBackend
from deepagents.graph import DeepAgentState, create_deep_agent
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.subagents import create_sub_agent

REPLACED = (
    "FilesystemMiddleware", "SubAgentMiddleware", "SummarizationMiddleware",
    "AnthropicPromptCachingMiddleware", "BedrockPromptCachingMiddleware",
    "FireworksPromptCachingMiddleware", "OpenAIPromptCachingMiddleware",
    "UnsupportedContentMiddleware", "ModelRefusalMiddleware",
)
HELLO = {"messages": ["hello"]}


class Model(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def agent(*replies, middleware=(), **options):
    replaced = [type(name, (AgentMiddleware,), {})() for name in REPLACED]
    model = Model(messages=iter([*replies, AIMessage("done")]))
    return create_deep_agent(model=model, middleware=[*replaced, *middleware], **options)


def calls(name, *args):
    return AIMessage("", tool_calls=[{"name": name, "args": a, "id": str(i)} for i, a in enumerate(args)])


def state(**fields):
    return type("State", (DeepAgentState,), {"__annotations__": fields})


def hook(function, name="before_agent"):
    return type("Hook", (AgentMiddleware,), {name: function})()


def hook_named(name, function, on):
    return type(name, (AgentMiddleware,), {on: function})()


def tool_texts(result):
    return [m.content for m in result["messages"] if isinstance(m, ToolMessage)]


@tool
def write(value: Any, call_id: Annotated[str, InjectedToolCallId]) -> Command:
    """Write to `key`."""
    value = Overwrite(value["overwrite"]) if isinstance(value, dict) else value
    return Command(update={"key": value, "messages": [ToolMessage("ok", tool_call_id=call_id)]})


# Values


@pytest.mark.parametrize(
    "value",
    [
        {"__host__": 0}, {"a": [{"__host__": 0, "b": 1}]}, {"__overwrite__": 1}, {"type": "__overwrite__", "value": 1},
        Overwrite([1]), [Overwrite(1)], {1: "a"}, (1, 2), math.inf, 1.0, 10**30, True, "\ud800", {"\ud800": 1},
        AIMessage("kept", id="1"), None,
    ],
    ids=repr,
)
def test_state_values_come_back_as_they_were(value):
    seen = []
    watch = hook(lambda self, state: seen.append(state["key"]))
    result = agent(middleware=[watch], state_schema=state(key=NotRequired[Any])).invoke({**HELLO, "key": value})
    for got in (result["key"], seen[0]):
        assert got == value
        assert type(got) is type(value)


def test_input_keys_that_look_like_references():
    assert len(agent().invoke({**HELLO, "__host__": 0})["messages"]) == 2


# Steps


@pytest.mark.parametrize("limit", [-1, 0])
def test_recursion_limit_must_be_positive(limit):
    with pytest.raises(ValueError, match="^recursion_limit must be at least 1$"):
        agent().invoke(HELLO, {"recursion_limit": limit})


def test_recursion_limit_counts_the_last_step():
    with pytest.raises(GraphRecursionError, match="^Recursion limit of 3 reached"):
        agent().invoke(HELLO, {"recursion_limit": 3})
    assert len(agent().invoke(HELLO, {"recursion_limit": 4})["messages"]) == 2


# Channels


@pytest.mark.parametrize(
    ("writes", "want"),
    [
        ([[1], [1]], [2]),
        ([[1]], [1]),
        ([{"overwrite": [9]}, [1]], [9]),
        ([[1], {"overwrite": [9]}], [9]),
        ([{"overwrite": None}, [1]], []),
    ],
)
def test_delta_channel_reduces_a_step_in_one_batch(writes, want):
    schema = state(key=Annotated[list, DeltaChannel(lambda old, new: old + [len(new)])])
    made = agent(calls("write", *[{"value": w} for w in writes]), tools=[write], state_schema=schema)
    assert made.invoke(HELLO)["key"] == want


def test_delta_channel_starts_empty_and_takes_one_overwrite():
    schema = state(key=Annotated[list, DeltaChannel(lambda old, new: old + new)])
    assert agent(state_schema=schema).invoke(HELLO)["key"] == []
    twice = [{"value": {"overwrite": [n]}} for n in (1, 2)]
    with pytest.raises(InvalidUpdateError, match="^Can receive only one Overwrite value per super-step."):
        agent(calls("write", *twice), tools=[write], state_schema=schema).invoke(HELLO)


@pytest.mark.parametrize(
    "update",
    [Overwrite(["new"]), {"__overwrite__": ["new"]}, {"type": "__overwrite__", "value": ["new"], "more": 1}],
    ids=repr,
)
def test_overwrite_skips_the_reducer(update):
    schema = state(key=Annotated[list[str], operator.add])
    made = agent(middleware=[hook(lambda self, state: {"key": update})], state_schema=schema)
    assert made.invoke({**HELLO, "key": ["first"]})["key"] == ["new"]


@pytest.mark.parametrize(("messages", "want"), [([("user", "new")], ["new", "done"]), (None, ["done"])])
def test_overwrite_of_the_conversation(messages, want):
    made = agent(middleware=[hook(lambda self, state: {"messages": Overwrite(messages)})])
    assert [m.content for m in made.invoke(HELLO)["messages"]] == want


def test_two_writes_to_a_last_value_channel():
    made = agent(calls("write", {"value": [1]}, {"value": [2]}), tools=[write], state_schema=state(key=NotRequired[Any]))
    with pytest.raises(InvalidUpdateError) as error:
        made.invoke(HELLO)
    assert str(error.value) == (
        "At key 'key': Can receive only one value per step. Use an Annotated key to handle multiple values.\n"
        "For troubleshooting, visit: https://docs.langchain.com/oss/python/langgraph/errors/INVALID_CONCURRENT_GRAPH_UPDATE"
    )


class Odd:
    def __str__(self):
        return "odd!"


@pytest.mark.parametrize("value", [42, 0, True, 1.5, "text", [1], [], (), Odd()], ids=str)
def test_a_hook_may_only_return_an_update(value):
    with pytest.raises(InvalidUpdateError) as error:
        agent(middleware=[hook(lambda self, state: value)]).invoke(HELLO)
    assert str(error.value) == (
        f"Expected dict, got {value}\n"
        "For troubleshooting, visit: https://docs.langchain.com/oss/python/langgraph/errors/INVALID_GRAPH_NODE_RETURN_VALUE"
    )


def test_a_hook_may_return_a_command():
    made = agent(middleware=[hook(lambda self, state: Command(update={"key": 1}))], state_schema=state(key=NotRequired[int]))
    assert made.invoke(HELLO)["key"] == 1


def test_no_input():
    with pytest.raises(EmptyInputError, match="^Received no input for __start__$"):
        agent().invoke(None)


# What hooks and tools are given


def test_hook_arguments():
    seen = []

    def everything(self, state, *, config, runtime, store, writer):
        seen.append((config["configurable"]["name"], config["recursion_limit"], store, callable(writer)))

    agent(middleware=[hook(everything)]).invoke(HELLO, {"configurable": {"name": "test"}})
    agent(middleware=[hook(lambda self, state, config: seen.append(type(config["configurable"])))]).invoke(HELLO)
    agent(middleware=[hook(lambda self, state, config: seen.append(config["recursion_limit"]))]).invoke(HELLO, {"recursion_limit": 7})
    assert seen == [("test", 9999, None, True), dict, 7]


@pytest.mark.filterwarnings("ignore:The 'config' parameter")
def test_a_hook_argument_of_another_type_is_left_alone():
    seen = []

    def mine(self, state, config: int = 7):
        seen.append(config)

    agent(middleware=[hook(mine)]).invoke(HELLO)
    assert seen == [7]


def test_an_async_hook_in_a_sync_run():
    async def abefore_agent(self, state):
        return None

    with pytest.raises(TypeError, match='^No synchronous function provided to "abefore_agent".\nEither initialize'):
        agent(middleware=[hook(abefore_agent, "abefore_agent")]).invoke(HELLO)


@tool
def labelled(x: Annotated[str, InjectedState("label")]) -> str:
    """Return the label."""
    return x


@tool
def defaulted(x: Annotated[str, InjectedState("label")] = "none") -> str:
    """Return the label."""
    return x


@tool
def mixed(a: str, runtime: ToolRuntime) -> str:
    """Return the label."""
    return a + runtime.tool_call_id + runtime.state["label"]


@tool
def stored(store: Annotated[Any, InjectedStore()]) -> str:
    """Use the store."""
    return "stored"


LABEL = state(label=NotRequired[str])


@pytest.mark.parametrize(
    ("used", "args", "extra", "want"),
    [
        (labelled, {}, {"label": "ok"}, "ok"),
        (labelled, {"x": "forged"}, {"label": "ok"}, "ok"),
        (defaulted, {}, {"label": "ok"}, "ok"),
        (defaulted, {"x": "forged"}, {}, "none"),
        (mixed, {"a": "q", "runtime": "forged"}, {"label": "ok"}, "q0ok"),
        (
            mixed, {"a": [1]}, {},
            "Error invoking tool 'mixed' with kwargs {'a': [1]} with error:\n"
            " a: Input should be a valid string\n Please fix the error and try again.",
        ),
    ],
)
def test_injected_arguments(used, args, extra, want):
    made = agent(calls(used.name, args), tools=[used], state_schema=LABEL)
    assert tool_texts(made.invoke({**HELLO, **extra})) == [want]


def test_injected_arguments_that_are_missing():
    with pytest.raises(KeyError) as error:
        agent(calls("labelled", {}), tools=[labelled], state_schema=LABEL).invoke(HELLO)
    assert error.value.args == ("label",)
    with pytest.raises(ValueError, match="^Cannot inject store into tools with InjectedStore annotations"):
        agent(calls("stored", {}), tools=[stored]).invoke(HELLO)


@pytest.mark.parametrize(
    ("prompt", "want"), [(SystemMessage(""), ""), (SystemMessage([]), []), ("", None), (None, None), ("x", "x")], ids=repr
)
def test_system_prompt(prompt, want):
    seen = []

    def wrap_model_call(self, request, handler):
        seen.append(request.system_message and request.system_message.content)
        return handler(request)

    agent(middleware=[hook(wrap_model_call, "wrap_model_call")], system_prompt=prompt).invoke(HELLO)
    assert seen == [want]


# Tool calls of one turn


def test_sync_calls_run_at_the_same_time():
    barrier = threading.Barrier(5, timeout=5)

    @tool
    def meet(n: int) -> str:
        """Meet."""
        barrier.wait()
        return f"r{n}"

    made = agent(calls("meet", *[{"n": n} for n in range(5)]), tools=[meet])
    assert tool_texts(made.invoke(HELLO)) == [f"r{n}" for n in range(5)]


def test_wrapped_calls_run_at_the_same_time_each_in_one_thread():
    barrier = threading.Barrier(2, timeout=5)
    local = threading.local()

    @tool
    def meet(n: int) -> str:
        """Meet."""
        barrier.wait()
        return f"{n} in {local.call}"

    def wrap_tool_call(self, request, handler):
        local.call = request.tool_call["id"]
        barrier.wait()
        first = handler(request)
        assert first.content == handler(request).content
        return first

    made = agent(calls("meet", {"n": 0}, {"n": 1}), tools=[meet], middleware=[hook(wrap_tool_call, "wrap_tool_call")])
    assert tool_texts(made.invoke(HELLO)) == ["0 in 0", "1 in 1"]


@pytest.mark.asyncio
async def test_async_calls_run_at_the_same_time_and_start_in_order():
    barrier = asyncio.Barrier(20)
    started = []

    @tool
    async def meet(n: int) -> str:
        """Meet."""
        started.append(n)
        await asyncio.wait_for(barrier.wait(), 5)
        return f"r{n}"

    made = agent(calls("meet", *[{"n": n} for n in range(20)]), tools=[meet])
    assert tool_texts(await made.ainvoke(HELLO)) == [f"r{n}" for n in range(20)]
    assert started == list(range(20))


def test_sync_failure_waits_for_the_other_calls():
    ended = []

    @tool
    def sleep(n: float, fail: bool) -> str:
        """Sleep."""
        time.sleep(n)
        ended.append(n)
        if fail:
            raise KeyError(str(n))
        return "ok"

    args = [{"n": 0.3, "fail": True}, {"n": 0.05, "fail": True}, {"n": 0.5, "fail": False}]
    with pytest.raises(KeyError, match="0.05"):
        agent(calls("sleep", *args), tools=[sleep]).invoke(HELLO)
    assert ended == [0.05, 0.3, 0.5]


@pytest.mark.asyncio
async def test_async_failure_cancels_the_other_calls():
    log = []

    @tool
    async def sleep(n: float, fail: bool) -> str:
        """Sleep."""
        try:
            await asyncio.sleep(n)
        except asyncio.CancelledError:
            log.append(f"cancelled {n:.0f}")
            raise
        if fail:
            raise KeyError(str(n))
        return "ok"

    args = [{"n": 30, "fail": False}, {"n": 0.05, "fail": True}, {"n": 31, "fail": False}]

    async def awrap_tool_call(self, request, handler):
        try:
            return await handler(request)
        finally:
            log.append("wrapper left")

    for middleware in ([], [hook(awrap_tool_call, "awrap_tool_call")]):
        log.clear()
        made = agent(calls("sleep", *args), AIMessage("again"), tools=[sleep], middleware=middleware)
        with pytest.raises(KeyError, match="0.05"):
            await asyncio.wait_for(made.ainvoke(HELLO), 5)
        assert sorted(x for x in log if x != "wrapper left") == ["cancelled 30", "cancelled 31"]
        assert log.count("wrapper left") == 3 * len(middleware)


@pytest.mark.parametrize("limit", [1, 2])
def test_max_concurrency(limit):
    running, most = [], []

    @tool
    def work(n: int) -> str:
        """Work."""
        running.append(n)
        most.append(len(running))
        time.sleep(0.02)
        running.remove(n)
        return f"r{n}"

    made = agent(calls("work", *[{"n": n} for n in range(6)]), tools=[work])
    assert tool_texts(made.invoke(HELLO, {"max_concurrency": limit})) == [f"r{n}" for n in range(6)]
    assert max(most) == limit


# Channel annotations


@pytest.mark.parametrize("kind", [Sequence, MutableSequence, Mapping])
@pytest.mark.parametrize("make", [lambda: DeltaChannel(lambda old, new: old), lambda: operator.or_], ids=["delta", "fold"])
def test_abstract_collections_start_empty(kind, make):
    want = {} if kind is Mapping else []
    seen = []
    watch = hook(lambda self, state: seen.append(state["key"]))
    result = agent(middleware=[watch], state_schema=state(key=Annotated[kind, make()])).invoke(HELLO)
    assert seen == [want]
    assert result["key"] == want


@pytest.mark.parametrize("kind", [Sequence, Mapping])
def test_overwrite_of_nothing_empties_an_abstract_delta_channel(kind):
    schema = state(key=Annotated[kind, DeltaChannel(lambda old, new: old)])
    made = agent(calls("write", {"value": {"overwrite": None}}), tools=[write], state_schema=schema)
    assert made.invoke(HELLO)["key"] == ({} if kind is Mapping else [])


def test_a_reducer_counts_only_as_the_last_annotation():
    schema = state(key=Annotated[int, operator.add, "note"])
    with pytest.raises(InvalidUpdateError, match="^At key 'key': Can receive only one value per step."):
        agent(calls("write", {"value": 1}, {"value": 2}), tools=[write], state_schema=schema).invoke(HELLO)


def test_a_reducer_must_take_two_arguments():
    with pytest.raises(ValueError, match="^Invalid reducer signature"):
        agent(state_schema=state(key=Annotated[list, lambda only: only])).invoke(HELLO)


# Jumps


def test_a_jump_to_tools_with_nothing_pending_has_no_effect():
    @tool(return_direct=True)
    def direct_tool() -> str:
        """Answer at once."""
        return "old"

    def jump(self, state):
        return {"jump_to": "tools"}

    jump.__can_jump_to__ = ["tools"]
    history = [HumanMessage("hi"), calls("direct_tool", {}), ToolMessage("old", tool_call_id="0", name="direct_tool")]
    made = agent(middleware=[hook(jump, "before_model")], tools=[direct_tool])
    result = made.invoke({"messages": history})
    assert [m.content for m in result["messages"]] == ["hi", "", "old", "done"]


# Overrides


class Outer(AgentMiddleware):
    def wrap_model_call(self, request, handler):
        return handler(request.override(state={**request.state, "label": "model"}))

    def wrap_tool_call(self, request, handler):
        return handler(request.override(state={**request.state, "label": "overridden"}))


class Inner(AgentMiddleware):
    def __init__(self):
        super().__init__()
        self.seen = []

    def wrap_model_call(self, request, handler):
        self.seen.append(request.state["label"])
        return handler(request)

    def wrap_tool_call(self, request, handler):
        self.seen.append(request.state["label"])
        return handler(request)


def test_an_overridden_state_reaches_inner_wrappers_and_the_tool():
    inner = Inner()
    made = agent(
        calls("labelled", {}), middleware=[Outer(), inner], tools=[labelled], state_schema=state(label=str)
    )
    assert tool_texts(made.invoke({**HELLO, "label": "original"})) == ["overridden"]
    assert inner.seen == ["model", "overridden", "model"]


# Other channels of messages


@pytest.mark.parametrize(
    "annotation",
    [Annotated[list, add_messages], Annotated[list, DeltaChannel(_messages_delta_reducer)]],
    ids=["fold", "delta"],
)
def test_another_channel_of_messages(annotation):
    def add(self, state):
        return {"history": [HumanMessage("h1", id="h1")]}

    seen = []

    def look(self, state):
        seen.append([m.content for m in state["history"]])

    schema = state(history=NotRequired[annotation])
    middleware = [hook(add), hook_named("Look", look, "before_model")]
    made = agent(AIMessage("done"), middleware=middleware, state_schema=schema)
    result = made.invoke({**HELLO, "history": [HumanMessage("h0", id="h0")]})
    assert [(type(m), m.content) for m in result["history"]] == [(HumanMessage, "h0"), (HumanMessage, "h1")]
    assert seen == [["h0", "h1"]]
    assert [m.content for m in result["messages"]] == ["hello", "done"]
    assert made.invoke(HELLO)["history"][0].content == "h1"


# Messages holding what JSON cannot carry


class Odd:
    pass


WHEN = datetime.datetime(2026, 1, 1)


def test_message_fields_come_back_as_they_were():
    odd = Odd()
    asked = HumanMessage("hi", additional_kwargs={"when": WHEN, "pair": (1, 2)})
    plain = {"role": "user", "content": "more", "additional_kwargs": {"o": odd}}
    result = agent().invoke({"messages": [asked, plain]})
    first, second, _ = result["messages"]
    assert first.additional_kwargs == {"when": WHEN, "pair": (1, 2)}
    assert second.additional_kwargs["o"] is odd


def test_tool_arguments_and_artifacts_json_cannot_carry():
    odd = Odd()

    @tool
    def show(x: Any, call_id: Annotated[str, InjectedToolCallId]) -> ToolMessage:
        """Show `x`."""
        return ToolMessage(repr(x), tool_call_id=call_id, artifact={"o": odd})

    class Watch(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            assert request.tool_call["args"] == {"x": WHEN}
            return handler(request)

    result = agent(calls("show", {"x": WHEN}), middleware=[Watch()], tools=[show]).invoke(HELLO)
    assert tool_texts(result) == [repr(WHEN)]
    assert result["messages"][2].artifact["o"] is odd
    assert result["messages"][1].tool_calls[0]["args"] == {"x": WHEN}


# Input and output schemas


def test_a_key_left_out_of_the_input_is_dropped():
    seen = []
    watch = hook(lambda self, state: seen.append(("priv" in state, "both" in state)))
    schema = state(
        priv=NotRequired[Annotated[int, OmitFromSchema(input=True, output=False)]],
        both=NotRequired[Annotated[int, PrivateStateAttr]],
    )
    result = agent(middleware=[watch], state_schema=schema).invoke({**HELLO, "priv": 7, "both": 7})
    assert seen == [(False, False)]
    assert set(result) == {"messages"}


def test_a_key_is_input_and_output_if_any_schema_says_so():
    class Hides(AgentMiddleware):
        state_schema = state(key=NotRequired[Annotated[int, PrivateStateAttr]])

    result = agent(middleware=[Hides()], state_schema=state(key=NotRequired[int])).invoke({**HELLO, "key": 1})
    assert result["key"] == 1


@pytest.mark.parametrize("channel", [EphemeralValue, UntrackedValue])
def test_an_unguarded_channel_keeps_the_last_write(channel):
    schema = state(key=NotRequired[Annotated[int, channel(int, guard=False)]])
    seen = []
    watch = hook(lambda self, state: seen.append(state.get("key")), "before_model")
    made = agent(calls("write", {"value": 1}, {"value": 2}), middleware=[watch], tools=[write], state_schema=schema)
    made.invoke(HELLO)
    assert seen == [None, 2]


def test_the_runtime_lists_the_tools():
    @tool
    def names(runtime: ToolRuntime) -> str:
        """Name the tools."""
        return ",".join(sorted(t.name for t in runtime.tools))

    class Watch(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            assert names in request.runtime.tools
            return handler(request)

    result = agent(calls("names", {}), middleware=[Watch()], tools=[names, write]).invoke(HELLO)
    assert tool_texts(result) == ["names,write"]


def test_a_tool_may_not_update_with_a_list_of_pairs():
    @tool
    def pairs(call_id: Annotated[str, InjectedToolCallId]) -> Command:
        """Write pairs."""
        return Command(update=[("key", 5), ("messages", [ToolMessage("ok", tool_call_id=call_id)])])

    made = agent(calls("pairs", {}), tools=[pairs], state_schema=state(key=NotRequired[int]))
    with pytest.raises(ValueError, match=r"^Tools can provide a list of messages in Command.update only .*for tool 'pairs'"):
        made.invoke(HELLO)


def test_a_hook_may_update_with_a_list_of_pairs():
    watch = hook(lambda self, state: Command(update=[("key", 5)]))
    assert agent(middleware=[watch], state_schema=state(key=NotRequired[int])).invoke(HELLO)["key"] == 5


def test_the_model_is_bound_even_with_nothing_to_bind():
    bound = []

    class Counted(Model):
        def bind(self, **kwargs):
            bound.append(kwargs)
            return super().bind(**kwargs)

    class NoTools(AgentMiddleware):
        def wrap_model_call(self, request, handler):
            return handler(request.override(tools=[]))

    replaced = [type(name, (AgentMiddleware,), {})() for name in REPLACED]
    model = Counted(messages=iter([AIMessage("done")]))
    create_deep_agent(model=model, middleware=[*replaced, NoTools()]).invoke(HELLO)
    assert bound == [{}]


# What reaches the model as the system message


class Recording(Model):
    provider: str
    systems: list

    def _get_ls_params(self, stop=None, **kwargs):
        return {"ls_provider": self.provider}

    def _generate(self, messages, *args, **kwargs):
        self.systems.append(next((m.content for m in messages if isinstance(m, SystemMessage)), None))
        return super()._generate(messages, *args, **kwargs)


SUFFIX = {"system_prompt_suffix": "SUF é"}


@pytest.mark.parametrize(
    ("name", "overlay", "given", "sent"),
    [
        ("suffix", SUFFIX, "Héllo", "Héllo\n\nSUF é"),
        ("suffix-empty", SUFFIX, "", "\n\nSUF é"),
        ("suffix-none", SUFFIX, None, "SUF é"),
        ("base", {"base_system_prompt": "BASE"}, "Héllo", "Héllo\n\nBASE"),
        ("base-empty", {"base_system_prompt": ""}, "", None),
        ("both-empty", {"base_system_prompt": "PROFILE BASE", **SUFFIX}, "", "\n\nPROFILE BASE\n\nSUF é"),
        ("message", SUFFIX, SystemMessage("Héllo"), [{"type": "text", "text": "Héllo"}, {"type": "text", "text": "\n\nSUF é"}]),
        ("message-empty", SUFFIX, SystemMessage(""), [{"type": "text", "text": "\n\nSUF é"}]),
    ],
)
def test_a_profile_overlays_the_system_prompt(name, overlay, given, sent):
    register_harness_profile(f"overlay-{name}", HarnessProfile(**overlay))
    model = Recording(provider=f"overlay-{name}", messages=iter([AIMessage("done")]), systems=[])
    create_deep_agent(model=model, system_prompt=given).invoke(HELLO)
    assert model.systems == [sent]


@pytest.mark.parametrize("given", ["Héllo", ""])
def test_a_fork_is_sent_its_parents_system_message_with_memory(given):
    register_harness_profile("forkoverlay", HarnessProfile(system_prompt_suffix="SUF"))
    task = calls("task", {"description": "go", "subagent_type": "twin"})
    model = Recording(provider="forkoverlay", messages=iter([task, AIMessage("found"), AIMessage("done")]), systems=[])
    twin = {"name": "twin", "description": "A copy.", "mode": "fork"}
    built = create_deep_agent(model=model, system_prompt=given, subagents=[twin], memory=["/AGENTS.md"])
    built.invoke({**HELLO, "files": {"/AGENTS.md": {"content": "REMEMBERED", "encoding": "utf-8"}}})
    parent, fork, _ = model.systems
    assert "REMEMBERED" in str(parent)
    assert fork == parent


# What a harness profile and model resolution do to subagents


class Binding(Model):
    provider: str
    bound: list

    def _get_ls_params(self, stop=None, **kwargs):
        return {"ls_provider": self.provider}

    def bind_tools(self, tools, **kwargs):
        described = [(t["function"]["name"], t["function"]["description"]) if isinstance(t, dict) else (t.name, t.description) for t in tools]
        self.bound.append(dict(described))
        return self


@tool
def my_tool() -> str:
    """ORIG"""
    return "ran"


def test_a_subagent_inherits_the_callers_tools_not_the_parents_rewording():
    register_harness_profile("parentwords", HarnessProfile(tool_description_overrides={"my_tool": "PARENT"}))
    register_harness_profile("childwords", HarnessProfile(tool_description_overrides={"other": "CHILD"}))
    task = calls("task", {"description": "go", "subagent_type": "worker"})
    parent = Binding(provider="parentwords", messages=iter([task, AIMessage("done")]), bound=[])
    child = Binding(provider="childwords", messages=iter([AIMessage("found")]), bound=[])
    worker = {"name": "worker", "description": "Works.", "system_prompt": "Work.", "model": child}
    create_deep_agent(model=parent, tools=[my_tool], subagents=[worker]).invoke(HELLO)
    assert parent.bound[0]["my_tool"] == "PARENT"
    assert child.bound[0]["my_tool"] == "ORIG"


def test_an_empty_general_purpose_description_is_kept():
    described = GeneralPurposeSubagentProfile(description="")
    register_harness_profile("nowords", HarnessProfile(general_purpose_subagent=described))
    model = Binding(provider="nowords", messages=iter([AIMessage("done")]), bound=[])
    create_deep_agent(model=model).invoke(HELLO)
    assert "general-purpose: \n" in model.bound[0]["task"] + "\n"


def test_a_subagent_built_directly_resolves_its_model_name(monkeypatch):
    asked = []

    def init(spec, **kwargs):
        asked.append((spec, kwargs))
        return Model(messages=iter([AIMessage("done")]))

    monkeypatch.setattr("deepagents._models.init_chat_model", init)
    built = create_sub_agent({"name": "w", "description": "d", "model": "openai:gpt-5", "tools": []})
    assert asked == [("openai:gpt-5", {"use_responses_api": True})]
    assert built.invoke(HELLO)["messages"][-1].content == "done"


class Seeing(Model):
    seen: list = []

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(messages)
        return super()._generate(messages, *args, **kwargs)


@tool
def peek(store: Annotated[Any, InjectedStore()]) -> str:
    """Read the store."""
    return store.get(("n",), "k").value["v"]


@pytest.mark.parametrize("mode", ["isolated", "fork", "general-purpose"])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_subagent_reads_its_parents_store(mode, asynchronous):
    store = InMemoryStore()
    store.put(("n",), "k", {"v": "kept"})
    name = mode if mode == "general-purpose" else "worker"
    task = calls("task", {"description": "look", "subagent_type": name})
    replies = [calls("peek", {}), AIMessage("seen"), AIMessage("done")]
    own = Seeing(messages=iter(replies), seen=[])
    if mode == "general-purpose":
        own = Seeing(messages=iter([task, *replies]), seen=[])
        graph = create_deep_agent(model=own, tools=[peek], store=store)
    else:
        spec = {"name": "worker", "description": "w", "system_prompt": "p", "model": own, "tools": [peek]}
        if mode == "fork":
            spec["mode"] = "fork"
        main = Model(messages=iter([task, AIMessage("done")]))
        graph = create_deep_agent(model=main, tools=[peek], subagents=[spec], store=store)
    asyncio.run(graph.ainvoke(HELLO)) if asynchronous else graph.invoke(HELLO)
    assert any(m.content == "kept" for sent in own.seen for m in sent if isinstance(m, ToolMessage))


def thought(text, key):
    blocks = [{"type": "thinking", "thinking": text, "signature": "s"}, {"type": "text", "text": text}]
    return AIMessage(blocks, id=key, response_metadata={"model_provider": "anthropic"})


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_fork_drops_the_reasoning_bound_to_what_was_summarized(asynchronous):
    worker = Seeing(messages=iter([AIMessage("forked")]), seen=[])
    spec = {"name": "worker", "description": "w", "system_prompt": "p", "model": worker, "tools": [], "mode": "fork"}
    main = Model(messages=iter([calls("task", {"description": "look", "subagent_type": "worker"}), AIMessage("done")]))
    history = [HumanMessage("first", id="h0"), thought("before", "a1"), HumanMessage("next", id="h2"), thought("after", "a3")]
    event = {"cutoff_index": 1, "cutoff_message_id": "a1", "summary_message": HumanMessage("summary", id="s"),
             "file_path": None, "created_at_index": 3}
    summarized = hook(lambda self, state, runtime: {"_summarization_event": event})
    graph = create_deep_agent(model=main, subagents=[spec], middleware=[summarized])
    given = {"messages": history}
    asyncio.run(graph.ainvoke(given)) if asynchronous else graph.invoke(given)
    kinds = {m.id: [b["type"] for b in m.content] for m in worker.seen[0] if m.id in ("a1", "a3")}
    assert worker.seen[0][0].content == "summary"
    assert kinds == {"a1": ["text"], "a3": ["thinking", "text"]}


@pytest.mark.parametrize("use_async", [False, True])
def test_a_callers_filesystem_middleware_over_state_evicts(use_async):
    @tool
    def big() -> str:
        """Say a lot."""
        return "x" * 200_000

    replaced = [type(name, (AgentMiddleware,), {})() for name in REPLACED if name != "FilesystemMiddleware"]
    model = Model(messages=iter([calls("big", {}), AIMessage("done")]))
    graph = create_deep_agent(model=model, tools=[big], middleware=[*replaced, FilesystemMiddleware(backend=StateBackend())])
    result = asyncio.run(graph.ainvoke(HELLO)) if use_async else graph.invoke(HELLO)
    assert tool_texts(result)[0].startswith("Tool result too large")
    assert list(result["files"]) == ["/large_tool_results/0"]
