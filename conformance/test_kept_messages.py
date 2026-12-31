"""Messages that Blood sends once: every callback still gets the conversation as if it had crossed again."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from deepagents import _blood
from deepagents.graph import create_deep_agent
from deepagents.middleware.subagents import SubAgentMiddleware

USAGE = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}


@tool
def look(key: str, runtime: ToolRuntime) -> str:
    """Look."""
    return f"{key} after {len(runtime.state['messages'])}"


class Model:
    """Calls `look` for `turns` turns, `width` calls each, and keeps what it was sent."""

    def __init__(self, turns, width=1):
        self.turns = turns
        self.width = width
        self.sent = []

    def bind_tools(self, tools, **kwargs):
        return self

    def invoke(self, messages):
        self.sent.append(list(messages))
        turn = len(self.sent)
        if turn > self.turns:
            return AIMessage("done")
        calls = [{"name": "look", "args": {"key": f"{turn}.{i}"}, "id": f"c{turn}.{i}"} for i in range(self.width)]
        return AIMessage("", tool_calls=calls, usage_metadata=USAGE, additional_kwargs={"n": 1})

    async def ainvoke(self, messages):
        return self.invoke(messages)


def run(model, *middleware):
    return create_deep_agent(model=model, tools=[look], middleware=list(middleware)).invoke({"messages": ["go"]})["messages"]


def texts(messages):
    return [m.content for m in messages if m.type != "system"]


def wrapping(change):
    class Wrap(AgentMiddleware):
        def wrap_model_call(self, request, handler):
            return handler(change(request))

    return Wrap()


def test_a_conversation_crosses_once(monkeypatch):
    lines = []
    read = _blood._read

    def recorded(process):
        reply = read(process)
        lines.append(json.dumps(reply))
        return reply

    monkeypatch.setattr(_blood, "_read", recorded)
    model = Model(12)
    out = run(model, wrapping(lambda request: request))
    assert texts(model.sent[-1]) == texts(out)[:-1]
    # The result answers a tool call, is announced once, and is in the final state.
    assert sum("\"1.0 after 2" in line for line in lines) == 2


@pytest.mark.parametrize("is_async", [False, True])
def test_tool_sets_follow_each_wrapper_even_after_the_cache_fills(monkeypatch, is_async):
    announced = []
    read = _blood._read

    def recorded(process):
        reply = read(process)
        if "keep_tools" in reply:
            announced.append(reply["keep_tools"])
        return reply

    requested = []
    bound = []

    class Rotate(AgentMiddleware):
        def change(self, request):
            tools = request.tools
            n = len(requested) % 6
            chosen = tools[n:] + tools[:n]
            requested.append(chosen)
            tools.clear()
            return request.override(tools=chosen)

        def wrap_model_call(self, request, handler):
            return handler(self.change(request))

        async def awrap_model_call(self, request, handler):
            return await handler(self.change(request))

    class Recording(Model):
        def bind_tools(self, tools, **kwargs):
            bound.append(list(tools))
            return self

    monkeypatch.setattr(_blood, "_read", recorded)
    agent = create_deep_agent(model=Recording(7), tools=[look], middleware=[Rotate()])
    if is_async:
        result = asyncio.run(agent.ainvoke({"messages": ["go"]}))
    else:
        result = agent.invoke({"messages": ["go"]})
    assert result["messages"][-1].content == "done"
    assert len(requested) == len(bound) == 8
    assert all([id(t) for t in expected] == [id(t) for t in actual] for expected, actual in zip(requested, bound, strict=True))
    assert len(announced) == 4


@pytest.mark.parametrize("edit", [
    lambda m: setattr(m, "content", "edited"),
    lambda m: m.additional_kwargs.update(note="edited"),
    lambda m: setattr(m, "unknown_field", "edited"),
    lambda m: m.__dict__.update(name="edited"),
])
def test_an_edit_in_place_reaches_the_model_and_no_later_callback(edit):
    seen = []

    def change(request):
        first = request.messages[0]
        seen.append("edited" in repr(first))
        if len(seen) == 2:
            edit(first)
        return request

    model = Model(4)
    run(model, wrapping(change))
    assert seen == [False] * 5
    assert ["edited" in repr(sent[0]) for sent in model.sent] == [False, True, False, False, False]


def test_an_edit_that_compares_equal_still_crosses():
    def change(request):
        for m in request.messages:
            if isinstance(m, AIMessage):
                m.additional_kwargs["n"] = True
        return request

    model = Model(2)
    run(model, wrapping(change))
    assert [m.additional_kwargs["n"] is True for m in model.sent[-1] if isinstance(m, AIMessage)] == [True, True]


def backwards(value):
    if isinstance(value, dict):
        return {k: backwards(value[k]) for k in sorted(value, reverse=True)}
    return [backwards(v) for v in value] if isinstance(value, list) else value


@pytest.mark.parametrize("field", ["content", "additional_kwargs", "response_metadata", "tool_calls"])
@pytest.mark.parametrize("last", ["two", 2])
def test_an_edit_of_only_the_order_of_keys_still_crosses(field, last):
    pair = {"a": "one", "b": {"c": "one", "d": last}}

    class Pairs(Model):
        def invoke(self, messages):
            reply = super().invoke(messages)
            reply.content = [{"type": "text", "text": "hi", **pair}]
            reply.additional_kwargs = dict(pair)
            reply.response_metadata = dict(pair)
            for call in reply.tool_calls:
                call["args"] = {"key": "k", "other": dict(pair)}
            return reply

    def change(request):
        for m in request.messages:
            if isinstance(m, AIMessage):
                setattr(m, field, backwards(getattr(m, field)))
        return request

    model = Pairs(3)
    run(model, wrapping(change))
    sent = [getattr(m, field) for m in model.sent[-1] if isinstance(m, AIMessage)]
    assert len(sent) == 3
    if field == "tool_calls":
        sent = [call["args"] for calls in sent for call in calls]
    assert [json.dumps(value) for value in sent] == [json.dumps(backwards(value)) for value in sent]


def test_the_order_of_keys_in_a_message_of_the_user_still_crosses():
    def change(request):
        first = request.messages[0]
        first.additional_kwargs = backwards(first.additional_kwargs)
        return request

    model = Model(3)
    go = HumanMessage("go", additional_kwargs={"a": "one", "b": "two"})
    create_deep_agent(model=model, tools=[look], middleware=[wrapping(change)]).invoke({"messages": [go]})
    sent = [next(m for m in messages if m.type == "human") for messages in model.sent]
    assert [list(m.additional_kwargs) for m in sent] == [["b", "a"]] * 4


def test_a_message_given_twice_is_two_objects():
    seen = []

    class Editing(Model):
        def invoke(self, messages):
            reply = super().invoke(messages)
            own = [m for m in messages if m.type != "system"]
            first, *_, second, third = own
            assert len({id(m) for m in own}) == len(own)
            second.content = "edited"
            second.additional_kwargs["note"] = "edited"
            seen.append([(m.content, m.additional_kwargs) for m in (first, second, third)])
            return reply

    def change(request):
        first = request.messages[0]
        assert (first.content, first.additional_kwargs) == ("go", {})
        return request.override(messages=[*request.messages, first.model_copy(deep=True), first.model_copy(deep=True)])

    out = run(Editing(4), wrapping(change))
    assert seen == [[("go", {}), ("edited", {"note": "edited"}), ("go", {})]] * 5
    assert "edited" not in repr(out)


def test_a_model_that_edits_its_input_does_not_change_the_conversation():
    class Editing(Model):
        def invoke(self, messages):
            reply = super().invoke(messages)
            self.sent[-1] = texts(messages)
            for m in messages:
                m.content = "gone"
            return reply

    model = Editing(3)
    out = run(model)
    assert model.sent[-1] == texts(out)[:-1]
    assert "gone" not in texts(out)


def test_reordered_dropped_and_new_messages_cross_as_given():
    def change(request):
        return request.override(messages=[*request.messages[:0:-1], AIMessage("new"), request.messages[0]])

    model = Model(3)
    out = run(model, wrapping(change))
    assert texts(model.sent[-1]) == [*texts(out)[-2:0:-1], "new", "go"]


def test_concurrent_tools_and_runs_keep_their_own_messages():
    def one(_):
        model = Model(5, width=6)
        return texts(run(model)), [texts(s) for s in model.sent]

    alone = one(0)
    assert alone[0].count("5.0 after 30") == 1
    with ThreadPoolExecutor(4) as pool:
        assert all(found == alone for found in pool.map(one, range(8)))


def test_a_wrapper_that_replaced_a_shim_wrapper_reads_the_conversation(monkeypatch):
    seen = []
    original = SubAgentMiddleware.wrap_model_call

    def replaced(self, request, handler):
        seen.append(texts(request.messages))
        return original(self, request, handler)

    monkeypatch.setattr(SubAgentMiddleware, "wrap_model_call", replaced)
    model = Model(2)
    run(model)
    assert seen == [texts(sent) for sent in model.sent]


@pytest.mark.parametrize("is_async", [False, True])
def test_every_attempt_of_a_wrapper_gets_the_whole_conversation(is_async):
    class Flaky(Model):
        failures = 0

        def invoke(self, messages):
            if self.failures < 3 * (len(self.sent) + 1):
                self.failures += 1
                self.tried.append(texts(messages))
                raise ValueError("busy")
            return super().invoke(messages)

    class Retry(AgentMiddleware):
        def __init__(self, name):
            super().__init__()
            self.label = name

        @property
        def name(self):
            return self.label

        def wrap_model_call(self, request, handler):
            try:
                return handler(request)
            except ValueError:
                return handler(request)

        async def awrap_model_call(self, request, handler):
            try:
                return await handler(request)
            except ValueError:
                return await handler(request)

    model = Flaky(3)
    model.tried = []
    agent = create_deep_agent(model=model, tools=[look], middleware=[Retry("outer"), Retry("inner")])
    given = {"messages": ["go"]}
    out = texts((asyncio.run(agent.ainvoke(given)) if is_async else agent.invoke(given))["messages"])
    sent = [texts(messages) for messages in model.sent]
    assert sent == [out[: 2 * turn + 1] for turn in range(4)]
    assert model.tried == [messages for messages in sent for _ in range(3)]
