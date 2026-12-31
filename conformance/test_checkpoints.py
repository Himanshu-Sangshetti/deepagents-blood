"""Threads, resuming, questions to a person and `get_state`, checked the same way on both implementations.

Nothing here names the shim, so the file also runs against upstream, which is where every expectation comes from:

    PYTHONPATH=conformance/shim .venv/bin/python -m pytest conformance/test_checkpoints.py
    PYTHONPATH=.upstream/repo/libs/deepagents .venv/bin/python -m pytest conformance/test_checkpoints.py
"""

import asyncio
from typing import Annotated, Any, NotRequired

import pytest
from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware
from langchain.agents.middleware.types import AgentState
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import EmptyInputError, InvalidUpdateError
from langgraph.types import Command, GraphOutput, _interrupt_id, interrupt
from pydantic import ValidationError

from deepagents.graph import create_deep_agent
from deepagents.middleware.subagents import SubAgentMiddleware

STAND_INS = (
    "FilesystemMiddleware", "SummarizationMiddleware", "AnthropicPromptCachingMiddleware", "BedrockPromptCachingMiddleware",
    "FireworksPromptCachingMiddleware", "OpenAIPromptCachingMiddleware", "UnsupportedContentMiddleware", "ModelRefusalMiddleware",
)
ALL = ["approve", "edit", "reject", "respond"]
T1 = {"configurable": {"thread_id": "t1"}}
HELLO = {"messages": [HumanMessage("hello")]}


class Model(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def model(*replies):
    return Model(messages=iter([*replies, *[AIMessage(f"done {i}") for i in range(9)]]))


def stand_ins():
    return [type(name, (AgentMiddleware,), {})() for name in STAND_INS]


def agent(*replies, middleware=(), checkpointer=True, subagents=None, **options):
    none = [] if subagents else [type("SubAgentMiddleware", (AgentMiddleware,), {})()]
    saver = InMemorySaver() if checkpointer is True else checkpointer
    return create_deep_agent(
        model=model(*replies), middleware=[*stand_ins(), *none, *middleware], checkpointer=saver, subagents=subagents, **options
    )


def calls(*named):
    return AIMessage("", id="ask", tool_calls=[{"name": n, "args": a, "id": f"c{i}"} for i, (n, a) in enumerate(named)])


@pytest.fixture(params=["sync", "async"])
def go(request):
    """Runs a method of an agent, or its async twin."""

    def run(graph, name, *args, **kwargs):
        if request.param == "sync":
            return getattr(graph, name)(*args, **kwargs)
        return asyncio.run(getattr(graph, f"a{name}")(*args, **kwargs))

    return run


def texts(result):
    return [m.content for m in result["messages"]]


class Bench:
    """Tools that write down each run."""

    def __init__(self):
        self.ran = []
        self.broken = False

        @tool
        def send(to: str) -> str:
            """Send."""
            self.ran.append(f"send {to}")
            return f"sent to {to}"

        @tool
        def drop(what: str) -> str:
            """Drop."""
            self.ran.append(f"drop {what}")
            return f"dropped {what}"

        @tool
        def flaky(n: int) -> str:
            """Fail once."""
            self.ran.append(f"flaky {n}")
            if self.broken:
                raise ConnectionError("cut")
            return "worked"

        @tool
        def quiz(topic: str) -> str:
            """Ask twice."""
            self.ran.append(f"quiz {topic}")
            first = interrupt({"q": topic, "n": 1})
            second = interrupt({"q": topic, "n": 2, "after": first})
            return f"{topic}: {first}, {second}"

        self.tools = [send, drop, flaky, quiz]


def decide(*decisions):
    return Command(resume={"decisions": list(decisions)})


def test_a_thread_goes_on_and_others_do_not_see_it(go):
    graph = agent()
    assert texts(go(graph, "invoke", HELLO, T1)) == ["hello", "done 0"]
    assert texts(go(graph, "invoke", {"messages": "again"}, T1)) == ["hello", "done 0", "again", "done 1"]
    assert texts(go(graph, "invoke", HELLO, {"configurable": {"thread_id": "t2"}})) == ["hello", "done 2"]


def test_get_state(go):
    graph = agent()
    empty = go(graph, "get_state", T1)
    assert (empty.values, empty.next, empty.metadata, empty.tasks) == ({}, (), None, ())
    given = go(graph, "invoke", HELLO, T1)
    first = go(graph, "get_state", T1)
    assert first.values["messages"] == given["messages"]
    assert (first.next, first.tasks, first.interrupts) == ((), (), ())
    assert (first.metadata["source"], first.metadata["step"]) == ("loop", 3)
    go(graph, "invoke", HELLO, T1)
    second = go(graph, "get_state", T1)
    assert second.metadata["step"] == 8
    assert second.config["configurable"]["checkpoint_id"] > first.config["configurable"]["checkpoint_id"]
    old = go(graph, "get_state", first.config)
    assert texts(old.values) == ["hello", "done 0"]


def test_without_a_checkpointer(go):
    graph = agent(checkpointer=None)
    with pytest.raises(ValueError, match="^No checkpointer set$"):
        go(graph, "get_state", T1)
    with pytest.raises(RuntimeError, match=r"^Cannot use Command\(resume=\.\.\.\) without checkpointer$"):
        go(graph, "invoke", Command(resume=1), T1)
    with pytest.raises(EmptyInputError, match="^Received no input for __start__$"):
        go(graph, "invoke", None, T1)


def test_a_checkpointer_needs_a_thread(go):
    with pytest.raises(ValueError, match="Checkpointer requires one or more of the following 'configurable' keys: thread_id"):
        go(agent(), "invoke", HELLO)
    with pytest.raises(KeyError, match="thread_id"):
        go(agent(), "invoke", HELLO, {"configurable": {"other": 1}})
    with pytest.raises(EmptyInputError, match="Received no input"):
        go(agent(), "invoke", None, T1)


def test_question_for_a_gated_call(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True, "drop": False})
    paused = go(graph, "invoke", HELLO, T1)
    [question] = paused["__interrupt__"]
    assert question.value == {
        "action_requests": [
            {"name": "send", "args": {"to": "Ann"}, "description": "Tool execution requires approval\n\nTool: send\nArgs: {'to': 'Ann'}"}
        ],
        "review_configs": [{"action_name": "send", "allowed_decisions": ALL}],
    }
    assert "hitl_edited_tool_calls" not in paused
    state = go(graph, "get_state", T1)
    [task] = state.tasks
    assert state.next == ("HumanInTheLoopMiddleware.after_model",)
    assert task.name == "HumanInTheLoopMiddleware.after_model"
    assert task.path == ("__pregel_pull", "HumanInTheLoopMiddleware.after_model")
    assert state.interrupts == task.interrupts == (question,)
    assert question.id == _interrupt_id(f"{task.name}:{task.id}", 0)
    assert bench.ran == []


REJECTED = "User rejected the tool call for `send` with "
NOTICE = HumanInTheLoopMiddleware({}).edit_notice


@pytest.mark.parametrize(
    ("decision", "ran", "said", "status"),
    [
        ({"type": "approve"}, ["send Ann"], "sent to Ann", "success"),
        ({"type": "reject"}, [], REJECTED + "id c0. The tool was not executed. Do not retry this tool call unless the user explicitly requests it.", "error"),
        ({"type": "reject", "message": "not now"}, [], REJECTED + "reason: not now", "error"),
        ({"type": "respond", "message": "Ann knows"}, [], "Ann knows", "success"),
        (
            {"type": "edit", "edited_action": {"name": "send", "args": {"to": "Zoë"}}},
            ["send Zoë"],
            NOTICE + ' Executed instead: send with arguments {"to": "Zo\\u00eb"}.\n\nTool response:\nsent to Zoë',
            "success",
        ),
        (
            {"type": "edit", "edited_action": {"name": "drop", "args": {"what": "it"}}},
            ["drop it"],
            NOTICE + ' Executed instead: drop with arguments {"what": "it"}.\n\nTool response:\ndropped it',
            "success",
        ),
    ],
)
def test_decisions(go, decision, ran, said, status):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    done = go(graph, "invoke", decide(decision), T1)
    assert "__interrupt__" not in done
    assert bench.ran == ran
    human, ai, answer, last = done["messages"]
    assert (answer.content, answer.status, answer.tool_call_id) == (said, status, "c0")
    assert ai.tool_calls[0]["args"] == {"to": "Ann"}
    assert last.content == "done 0"
    kwargs = {"lc_source": "hitl_interrupt_decision", "lc_data": {"decision": decision["type"]}} if ran == [] else {}
    assert answer.additional_kwargs == kwargs
    assert go(graph, "get_state", T1).next == ()


@pytest.mark.parametrize(
    ("resume", "error", "text"),
    [
        ({"decisions": []}, ValueError, r"Number of human decisions \(0\) does not match number of hanging tool calls \(1\)\."),
        (
            {"decisions": [{"type": "edit"}]},
            ValueError,
            r"Unexpected human decision: \{'type': 'edit'\}\. Decision type 'edit' is not allowed for tool 'send'\. "
            r"Expected one of \['approve'\] based on the tool's configuration\.",
        ),
        ({"decision": 1}, KeyError, "decisions"),
        ({"decisions": [{}]}, KeyError, "type"),
        (True, TypeError, "'bool' object is not subscriptable"),
        ("yes", TypeError, "string indices must be integers, not 'str'"),
        (["approve"], TypeError, "list indices must be integers or slices, not str"),
        ({"decisions": 3}, TypeError, r"object of type 'int' has no len\(\)"),
    ],
)
def test_answers_that_make_no_sense(go, resume, error, text):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": {"allowed_decisions": ["approve"]}})
    go(graph, "invoke", HELLO, T1)
    with pytest.raises(error, match=text):
        go(graph, "invoke", Command(resume=resume), T1)
    assert bench.ran == []


def test_an_edit_to_a_tool_that_does_not_exist(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools[:2], interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    with pytest.raises(ValueError, match=r"^Reviewer edited tool call 'c0' to 'fly', which is not an available tool\. Available tools: drop, send\."):
        go(graph, "invoke", decide({"type": "edit", "edited_action": {"name": "fly", "args": {}}}), T1)


@pytest.mark.parametrize("config", [{}, {"allowed_decisions": []}, {"description": "x", "allowed": ["approve"]}])
def test_a_config_without_decisions(config):
    with pytest.raises(ValueError) as caught:
        agent(tools=Bench().tools, interrupt_on={"send": config})
    with pytest.raises(ValueError) as wanted:
        HumanInTheLoopMiddleware({"send": config})
    assert str(caught.value) == str(wanted.value)


def test_several_calls_in_one_question(go):
    bench = Bench()
    asked = calls(("send", {"to": "Ann"}), ("drop", {"what": "it"}), ("send", {"to": "Bob"}))
    graph = agent(asked, tools=bench.tools, interrupt_on={"send": True})
    [question] = go(graph, "invoke", HELLO, T1)["__interrupt__"]
    assert [a["args"]["to"] for a in question.value["action_requests"]] == ["Ann", "Bob"]
    done = go(graph, "invoke", decide({"type": "reject"}, {"type": "approve"}), T1)
    assert sorted(bench.ran) == ["drop it", "send Bob"]
    assert [m.tool_call_id for m in done["messages"] if m.type == "tool"] == ["c0", "c1", "c2"]


def test_when_and_description(go):
    bench = Bench()
    seen = []

    def when(request):
        seen.append((request.tool_call["name"], request.tool, request.runtime.tool_call_id, len(request.state["messages"])))
        return request.tool_call["args"]["to"] == "Bob"

    def describe(call, state, runtime):
        return f"{call['name']} {call['args']['to']} {call['type']} {len(state['messages'])} {runtime.context}"

    config = {"allowed_decisions": ["approve"], "when": when, "description": describe}
    graph = agent(calls(("send", {"to": "Ann"}), ("send", {"to": "Bob"})), tools=bench.tools, interrupt_on={"send": config})
    [question] = go(graph, "invoke", HELLO, T1)["__interrupt__"]
    assert [a["description"] for a in question.value["action_requests"]] == ["send Bob tool_call 2 None"]
    assert seen == [("send", None, "c0", 2), ("send", None, "c1", 2)]
    go(graph, "invoke", decide({"type": "approve"}), T1)
    assert sorted(bench.ran) == ["send Ann", "send Bob"]


def test_an_edit_does_not_reach_the_next_turn(go):
    bench = Bench()
    again = AIMessage("", id="ask2", tool_calls=[{"name": "send", "args": {"to": "Cy"}, "id": "c0"}])
    config = {"allowed_decisions": ALL, "when": lambda r: r.tool_call["args"]["to"] == "Ann"}
    graph = agent(calls(("send", {"to": "Ann"})), again, tools=bench.tools, interrupt_on={"send": config})
    go(graph, "invoke", HELLO, T1)
    go(graph, "invoke", decide({"type": "edit", "edited_action": {"name": "send", "args": {"to": "Bo"}}}), T1)
    assert bench.ran == ["send Bo", "send Cy"]
    assert go(graph, "get_state", T1).values["hitl_edited_tool_calls"] == {}


def test_new_input_leaves_a_question_behind(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    done = go(graph, "invoke", {"messages": "never mind"}, T1)
    assert "__interrupt__" not in done
    assert (bench.ran, done["messages"][-1].content) == ([], "done 0")
    assert go(graph, "get_state", T1).interrupts == ()


def test_a_question_stays_until_it_is_answered(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    first = go(graph, "invoke", HELLO, T1)["__interrupt__"]
    assert go(graph, "invoke", None, T1)["__interrupt__"] == first
    assert go(graph, "invoke", Command(resume={}), T1)["__interrupt__"] == first
    assert go(graph, "invoke", Command(resume={"0" * 32: "x"}), T1)["__interrupt__"] == first
    go(graph, "invoke", Command(resume={first[0].id: {"decisions": [{"type": "approve"}]}}), T1)
    assert bench.ran == ["send Ann"]


def test_a_tool_that_asks_twice(go):
    bench = Bench()
    graph = agent(calls(("quiz", {"topic": "art"})), tools=bench.tools)
    [one] = go(graph, "invoke", HELLO, T1)["__interrupt__"]
    [two] = go(graph, "invoke", Command(resume="blue"), T1)["__interrupt__"]
    assert (one.value, two.value) == ({"q": "art", "n": 1}, {"q": "art", "n": 2, "after": "blue"})
    [task] = go(graph, "get_state", T1).tasks
    assert (task.name, task.interrupts) == ("tools", (two,))
    assert [one.id, two.id] == [_interrupt_id(f"tools:{task.id}", n) for n in (0, 1)]
    done = go(graph, "invoke", Command(resume="red"), T1)
    assert done["messages"][2].content == "art: blue, red"
    assert bench.ran == ["quiz art"] * 3


def test_calls_that_are_done_do_not_run_again(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"}), ("quiz", {"topic": "a"}), ("quiz", {"topic": "b"})), tools=bench.tools)
    asked = go(graph, "invoke", HELLO, T1)["__interrupt__"]
    assert sorted(i.value["q"] for i in asked) == ["a", "b"]
    state = go(graph, "get_state", T1)
    assert state.next == ("tools", "tools")
    assert [t.path[:2] for t in state.tasks] == [("__pregel_push", i) for i in range(3)]
    assert [len(t.interrupts) for t in state.tasks] == [0, 1, 1]
    assert [t.result and t.result["messages"][0].content for t in state.tasks] == ["sent to Ann", None, None]
    with pytest.raises(RuntimeError, match="When there are multiple pending interrupts, you must specify the interrupt id when resuming"):
        go(graph, "invoke", Command(resume="x"), T1)
    for n in (1, 2):
        ids = {i.id: f"{i.value['q']}{n}" for i in asked}
        asked = go(graph, "invoke", Command(resume=ids), T1).get("__interrupt__")
    done = go(graph, "get_state", T1).values["messages"]
    assert [m.content for m in done if m.type == "tool"] == ["sent to Ann", "a: a1, a2", "b: b1, b2"]
    assert bench.ran.count("send Ann") == 1


def test_a_run_that_failed_goes_on_from_where_it_was(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"}), ("flaky", {"n": 1})), tools=[bench.tools[0], bench.tools[2]])
    bench.broken = True
    with pytest.raises(ConnectionError, match="cut"):
        go(graph, "invoke", HELLO, {**T1, "max_concurrency": 1})
    assert go(graph, "get_state", T1).next == ("tools",)
    bench.broken = False
    done = go(graph, "invoke", None, T1)
    assert texts(done) == ["hello", "", "sent to Ann", "worked", "done 0"]
    assert bench.ran == ["send Ann", "flaky 1", "flaky 1"]
    assert texts(go(graph, "invoke", None, T1)) == texts(done)


def test_an_older_checkpoint_starts_a_branch(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools)
    go(graph, "invoke", HELLO, T1)
    earlier = go(graph, "get_state", T1)
    while earlier.next != ("tools",):
        earlier = go(graph, "get_state", earlier.parent_config)
    done = go(graph, "invoke", None, earlier.config)
    assert texts(done) == ["hello", "", "sent to Ann", "done 1"]
    assert bench.ran == ["send Ann"] * 2
    assert go(graph, "get_state", T1).values["messages"] == done["messages"]
    asked = go(graph, "invoke", {"messages": "other"}, earlier.config)
    assert texts(asked)[-2:] == ["other", "done 2"]
    assert texts(asked)[2].startswith("Tool call send with id c0 did not complete")


def test_what_a_checkpoint_keeps(go):
    class Notes(AgentState):
        kept: NotRequired[int]
        lost: NotRequired[Annotated[int, UntrackedValue]]

    class Counter(AgentMiddleware):
        state_schema = Notes

        def before_model(self, state, runtime):
            return {"kept": state.get("kept", 0) + 1, "lost": state.get("lost", 0) + 1}

    graph = agent(middleware=[Counter()])
    for _ in range(2):
        out = go(graph, "invoke", HELLO, T1)
    assert (out["kept"], out["lost"]) == (2, 1)
    values = go(graph, "get_state", T1).values
    assert values["kept"] == 2
    assert "lost" not in values


def test_an_input_checkpoint_taken_up_again_leaves_no_input_behind(go):
    saver = InMemorySaver()
    graph = agent(AIMessage("one"), AIMessage("two"), AIMessage("again"), AIMessage("three"), checkpointer=saver)
    for prompt in ("first", "second"):
        go(graph, "invoke", {"messages": [HumanMessage(prompt)]}, T1)
    taken = next(snapshot for snapshot in graph.get_state_history(T1) if snapshot.metadata["source"] == "input")
    go(graph, "invoke", None, taken.config)
    assert "__start__" not in saver.get_tuple(T1).checkpoint["channel_values"]
    go(graph, "invoke", {"messages": [HumanMessage("third")]}, T1)
    assert "__start__" not in saver.get_tuple(T1).checkpoint["channel_values"]
    assert [set(snapshot.values) - {"messages"} for snapshot in graph.get_state_history(T1)] == [set()] * len(list(graph.get_state_history(T1)))


def test_an_agent_without_a_channel_does_not_show_it_and_does_not_lose_it(go):
    class WithThing(AgentState):
        thing: NotRequired[str]

    class Declares(AgentMiddleware):
        state_schema = WithThing

        def before_agent(self, state, runtime):
            return None if state.get("thing") else {"thing": "kept"}

    saver = InMemorySaver()
    declares = agent(AIMessage("one"), middleware=[Declares()], checkpointer=saver)
    go(declares, "invoke", HELLO, T1)
    lacks = agent(AIMessage("two"), checkpointer=saver)
    assert set(lacks.get_state(T1).values) == {"messages"}
    go(lacks, "invoke", {"messages": [HumanMessage("more")]}, T1)
    assert set(lacks.get_state(T1).values) == {"messages"}
    assert declares.get_state(T1).values["thing"] == "kept"


def test_update_state(go):
    graph = agent()
    with pytest.raises(InvalidUpdateError):
        go(graph, "update_state", T1, {"messages": "x"}, as_node="nobody")
    go(graph, "invoke", HELLO, T1)
    config = go(graph, "update_state", T1, {"messages": [HumanMessage("psst")]})
    state = go(graph, "get_state", T1)
    assert state.config == config
    assert (texts(state.values), state.next) == (["hello", "done 0", "psst"], ())
    assert (state.metadata["source"], state.metadata["step"]) == ("update", 4)
    asks = calls(("send", {"to": "Ann"}))
    bench = Bench()
    graph = agent(tools=bench.tools)
    go(graph, "invoke", HELLO, T1)
    go(graph, "update_state", T1, {"messages": [asks]}, as_node="model")
    assert go(graph, "get_state", T1).next == ("tools",)
    assert texts(go(graph, "invoke", None, T1))[-2:] == ["sent to Ann", "done 1"]


def test_a_fork_of_the_input_keeps_the_input(go):
    graph = agent()
    go(graph, "invoke", HELLO, T1)
    at = go(graph, "get_state", T1).config
    while (state := go(graph, "get_state", at)).metadata["source"] != "input":
        at = state.parent_config
    assert texts(go(graph, "invoke", None, at)) == ["hello", "done 1"]
    for n in (2, 3):
        newest = go(graph, "get_state", T1).config
        while (state := go(graph, "get_state", newest)).metadata["source"] != "fork":
            newest = state.parent_config
        assert state.next == ("__start__",)
        assert texts(go(graph, "invoke", None, newest)) == ["hello", f"done {n}"]


def test_an_answer_that_names_no_question_goes_to_the_call_that_asks(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"}), ("quiz", {"topic": "art"})), tools=bench.tools)
    go(graph, "invoke", HELLO, T1)
    go(graph, "update_state", T1, {"messages": []}, as_node="model")
    [second] = go(graph, "invoke", Command(resume="red"), T1)["__interrupt__"]
    assert second.value == {"q": "art", "n": 2, "after": "red"}


def test_question_without_a_checkpointer(go):
    bench = Bench()
    graph = agent(calls(("quiz", {"topic": "art"})), tools=bench.tools, checkpointer=None)
    [question] = go(graph, "invoke", HELLO)["__interrupt__"]
    assert question.value == {"q": "art", "n": 1}


def test_a_callers_own_middleware_asks_per_call(go):
    bench = Bench()
    review = HumanInTheLoopMiddleware({"send": True}, interrupt_mode="per_call")
    graph = agent(calls(("send", {"to": "Ann"}), ("send", {"to": "Bob"})), tools=bench.tools, middleware=[review])
    # Upstream lists them in the order the threads got there.
    asked = sorted(go(graph, "invoke", HELLO, T1)["__interrupt__"], key=lambda i: i.value["args"]["to"])
    assert [i.value["args"]["to"] for i in asked] == ["Ann", "Bob"]
    go(graph, "invoke", Command(resume={asked[0].id: {"type": "approve"}, asked[1].id: {"type": "reject"}}), T1)
    assert bench.ran == ["send Ann"]


@pytest.mark.parametrize("gate", ["inherited", "own", "off"])
def test_a_subagents_question_goes_through_its_parent(go, gate):
    bench = Bench()
    worker = {
        "name": "worker", "description": "Works.", "system_prompt": "", "tools": bench.tools, "middleware": stand_ins(),
        "model": model(AIMessage("", tool_calls=[{"name": "send", "args": {"to": "Ann"}, "id": "w0"}]), AIMessage("worked")),
    }
    if gate != "inherited":
        worker["interrupt_on"] = {"send": gate == "own"}
    task = calls(("task", {"description": "go", "subagent_type": "worker"}), ("drop", {"what": "it"}))
    graph = agent(task, tools=bench.tools, subagents=[worker], interrupt_on={"send": True} if gate != "own" else None)
    paused = go(graph, "invoke", HELLO, T1)
    if gate != "off":
        [question] = paused["__interrupt__"]
        assert question.value["action_requests"][0]["args"] == {"to": "Ann"}
        assert bench.ran == ["drop it"]
        assert go(graph, "get_state", T1).interrupts == (question,)
        paused = go(graph, "invoke", decide({"type": "approve"}), T1)
    assert sorted(bench.ran) == ["drop it", "send Ann"]
    assert [m.content for m in paused["messages"] if m.type == "tool"] == ["worked", "dropped it"]


def test_a_subagent_goes_on_from_its_own_checkpoint(go):
    bench = Bench()
    turns = [AIMessage("", tool_calls=[{"name": n, "args": a, "id": n}]) for n, a in (("send", {"to": "Ann"}), ("flaky", {"n": 1}))]
    worker = {
        "name": "worker", "description": "Works.", "system_prompt": "", "tools": bench.tools, "middleware": stand_ins(),
        "model": model(*turns, AIMessage("worked")),
    }
    graph = agent(calls(("task", {"description": "go", "subagent_type": "worker"})), subagents=[worker])
    bench.broken = True
    with pytest.raises(ConnectionError):
        go(graph, "invoke", HELLO, T1)
    bench.broken = False
    done = go(graph, "invoke", None, T1)
    assert bench.ran == ["send Ann", "flaky 1", "flaky 1"]
    assert done["messages"][2].content == "worked"


def listed(go, graph, config=T1, **options):
    """The history of a thread, newest first."""
    return go(Listed(graph), "history", config, **options)


class Listed:
    def __init__(self, graph):
        self.graph = graph

    def history(self, config, **options):
        return list(self.graph.get_state_history(config, **options))

    async def ahistory(self, config, **options):
        return [s async for s in self.graph.aget_state_history(config, **options)]


def outline(snapshot):
    tasks = [(t.name, t.path[:2], len(t.interrupts), t.error, sorted(t.result) if t.result else t.result) for t in snapshot.tasks]
    return snapshot.next, snapshot.metadata["step"], snapshot.metadata["source"], len(snapshot.values["messages"]), tasks


def pulled(name, result, asked=0):
    return (name, ("__pregel_pull", name), asked, None, result)


GATE = "HumanInTheLoopMiddleware.after_model"
PATCH = "PatchToolCallsMiddleware.before_agent"
NOTIFY = "_ParentNotifierMiddleware.after_agent"
INTO_TOOLS = [
    (("model",), 1, "loop", 1, [pulled("model", ["messages"])]),
    ((PATCH,), 0, "loop", 1, [pulled(PATCH, {})]),
    (("__start__",), -1, "input", 0, [pulled("__start__", ["messages"])]),
]


def test_what_finished_calls_wrote_shows_while_others_wait(go):
    bench = Bench()
    graph = agent(calls(("quiz", {"topic": "a"}), ("send", {"to": "Ann"}), ("quiz", {"topic": "b"})), tools=bench.tools)
    asked = go(graph, "invoke", HELLO, T1)
    assert texts(asked) == ["hello", "", "sent to Ann"]
    state = go(graph, "get_state", T1)
    assert texts(state.values) == ["hello", "", "sent to Ann"]
    assert state.values["messages"][2].id == asked["messages"][2].id == go(graph, "get_state", T1).values["messages"][2].id
    assert texts(go(graph, "get_state", state.config).values) == ["hello", ""], "a checkpoint that is named shows how its step began"
    ids = {i.value["q"]: i.id for i in asked["__interrupt__"]}
    go(graph, "invoke", Command(resume={ids["b"]: "1"}), T1)
    [two] = [i for i in go(graph, "get_state", T1).interrupts if i.value["q"] == "b"]
    part = go(graph, "invoke", Command(resume={two.id: "2"}), T1)
    assert texts(part) == ["hello", "", "sent to Ann", "b: 1, 2"]
    assert bench.ran.count("send Ann") == 1


def test_a_failed_call_shows_its_error_and_what_the_others_wrote(go):
    bench = Bench()
    bench.broken = True
    graph = agent(calls(("send", {"to": "Ann"}), ("flaky", {"n": 1})), tools=bench.tools)
    with pytest.raises(ConnectionError):
        go(graph, "invoke", HELLO, {**T1, "max_concurrency": 1})
    state = go(graph, "get_state", T1)
    assert texts(state.values) == ["hello", "", "sent to Ann"]
    assert [t.error for t in state.tasks] == [None, "ConnectionError('cut')"]
    assert state.next == ("tools",)
    bench.broken = False
    assert texts(go(graph, "invoke", None, T1)) == ["hello", "", "sent to Ann", "worked", "done 0"]
    assert bench.ran.count("send Ann") == 1


def test_a_model_that_failed_shows_its_error(go):
    graph = agent(ValueError("no message"))
    with pytest.raises(ValidationError) as raised:
        go(graph, "invoke", HELLO, T1)
    [task] = go(graph, "get_state", T1).tasks
    assert (task.name, task.error, task.result) == ("model", repr(raised.value), None)


def test_history(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    asked = ((GATE,), 2, "loop", 2, [pulled(GATE, None, 1)])
    assert [outline(s) for s in listed(go, graph)] == [asked, *INTO_TOOLS]
    go(graph, "invoke", decide({"type": "approve"}), T1)
    found = listed(go, graph)
    assert [outline(s) for s in found] == [
        ((), 7, "loop", 4, []),
        ((NOTIFY,), 6, "loop", 4, [pulled(NOTIFY, {})]),
        ((GATE,), 5, "loop", 4, [pulled(GATE, {})]),
        (("model",), 4, "loop", 3, [pulled("model", ["messages"])]),
        (("tools",), 3, "loop", 2, [("tools", ("__pregel_push", 0), 0, None, ["messages"])]),
        ((GATE,), 2, "loop", 2, [pulled(GATE, ["hitl_edited_tool_calls", "messages"], 1)]),
        *INTO_TOOLS,
    ]
    assert [s.parent_config for s in found] == [*[s.config for s in found[1:]], None]


def test_history_options(go):
    graph = agent(AIMessage("hi"))
    go(graph, "invoke", HELLO, T1)
    every = listed(go, graph)
    assert listed(go, graph, limit=2) == every[:2]
    assert listed(go, graph, limit=0) == []
    assert listed(go, graph, before=every[1].config) == every[2:]
    assert listed(go, graph, filter={"source": "input"}) == every[-1:]
    assert listed(go, graph, filter={"step": 1}) == [s for s in every if s.metadata["step"] == 1]
    assert listed(go, graph, filter={"other": 1}) == []
    assert listed(go, graph, every[2].config) == [every[2]]
    assert list(graph.get_state_history({"configurable": {"thread_id": "none"}})) == []


def test_a_replay_from_history(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    go(graph, "invoke", decide({"type": "approve"}), T1)
    found = listed(go, graph)
    [tools] = [s for s in found if s.next == ("tools",)]
    [gate] = [s for s in found if s.next == (GATE,) and s.interrupts]
    assert texts(go(graph, "invoke", None, tools.config))[2] == "sent to Ann"
    assert bench.ran == ["send Ann"] * 2
    assert len(go(graph, "invoke", None, gate.config)["__interrupt__"]) == 1, "a replay asks again"
    assert bench.ran == ["send Ann"] * 2


def test_an_answer_to_an_older_checkpoint(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    paused = go(graph, "get_state", T1).config
    go(graph, "update_state", T1, {"messages": [HumanMessage("note")]})
    done = go(graph, "invoke", decide({"type": "approve"}), paused)
    assert texts(done) == ["hello", "", "sent to Ann", "done 0"]
    assert bench.ran == ["send Ann"]
    assert texts(go(graph, "get_state", T1).values) == texts(done), "the branch is the thread now"


def test_an_answer_to_an_empty_thread_runs_the_model(go):
    graph = agent("hi", "ho")
    assert texts(go(graph, "invoke", Command(resume="x"), T1)) == ["hi"]
    assert [outline(s)[:4] for s in Listed(graph).history(T1)][-2:] == [((PATCH,), 0, "loop", 0), (("__start__",), -1, "input", 0)]
    assert texts(go(graph, "invoke", HELLO, T1)) == ["hi", "hello", "ho"]


def test_the_first_answer_to_an_older_checkpoint_stands(go):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    paused = go(graph, "get_state", T1).config
    go(graph, "invoke", decide({"type": "approve"}), T1)
    again = go(graph, "invoke", decide({"type": "reject"}), paused)
    assert texts(again) == ["hello", "", "sent to Ann", "done 1"]
    assert bench.ran == ["send Ann"] * 2


def test_a_branch_leaves_the_other_one_whole(go):
    graph = agent(AIMessage("one", id="one"), AIMessage("two", id="two"))
    go(graph, "invoke", HELLO, T1)
    tip = go(graph, "get_state", T1).config
    [before] = [s for s in listed(go, graph) if s.next == ("model",)]
    go(graph, "update_state", before.config, {"messages": [AIMessage("other", id="other")]}, as_node="model")
    for i in range(3):
        go(graph, "update_state", T1, {"messages": [AIMessage(f"more {i}", id=f"more{i}")]}, as_node="model")
    assert texts(go(graph, "get_state", tip).values) == ["hello", "one"]


def test_version_two(go):
    graph = agent(calls(("send", {"to": "Ann"})), tools=Bench().tools, interrupt_on={"send": True})
    asked = go(graph, "invoke", HELLO, T1, version="v2")
    assert (type(asked), len(asked.interrupts), texts(asked.value)) == (GraphOutput, 1, ["hello", ""])
    assert "__interrupt__" not in asked.value
    done = go(graph, "invoke", decide({"type": "approve"}), T1, version="v2")
    assert (done.interrupts, texts(done.value)) == ((), ["hello", "", "sent to Ann", "done 0"])


def test_a_thread_id_that_is_a_number(go):
    graph = agent(calls(("send", {"to": "Ann"})), tools=Bench().tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, {"configurable": {"thread_id": 5}})
    five = {"configurable": {"thread_id": "5"}}
    assert texts(go(graph, "invoke", decide({"type": "approve"}), five))[2] == "sent to Ann"
    assert go(graph, "get_state", {"configurable": {"thread_id": 5}}).config["configurable"]["thread_id"] == "5"


def test_update_state_without_a_node(go):
    graph = agent(AIMessage("hi"))
    go(graph, "update_state", T1, {"messages": [HumanMessage("first")]})
    state = go(graph, "get_state", T1)
    assert (state.next, state.metadata["step"], state.metadata["source"]) == ((PATCH,), 0, "update")
    go(graph, "update_state", T1, {"messages": [AIMessage("made up")]}, as_node="model")
    go(graph, "update_state", T1, {"messages": [HumanMessage("second")]})
    assert go(graph, "get_state", T1).next == (PATCH,), "an update is not a run of the node it names"
    assert texts(go(graph, "invoke", None, T1)) == ["first", "made up", "second", "hi"]


@pytest.mark.parametrize(("given", "error", "text"), [
    ("a", TypeError, "string indices must be integers, not 'str'"),
    ("abc", ValueError, "Number of human decisions (3) does not match number of hanging tool calls (1)."),
    ({"type": "approve"}, KeyError, "0"),
])
def test_decisions_that_are_no_list(go, given, error, text):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools, interrupt_on={"send": True})
    go(graph, "invoke", HELLO, T1)
    with pytest.raises(error) as raised:
        go(graph, "invoke", Command(resume={"decisions": given}), T1)
    assert text in str(raised.value)
    assert bench.ran == []


@pytest.mark.parametrize(("name", "kept", "waiting"), [
    ("interrupt_before_nodes", ["hello", ""], ("tools",)),
    ("interrupt_after_nodes", ["hello", ""], ("tools",)),
])
def test_stop_points_assigned_to_the_agent(go, name, kept, waiting):
    bench = Bench()
    graph = agent(calls(("send", {"to": "Ann"})), tools=bench.tools)
    setattr(graph, name, ["tools" if name == "interrupt_before_nodes" else "model"])
    assert texts(go(graph, "invoke", HELLO, T1)) == kept
    assert go(graph, "get_state", T1).next == waiting
    assert bench.ran == []


def test_a_tool_that_fails_beside_others_leaves_the_connection_in_step() -> None:
    """The finished calls are recorded after `ainvoke` has cancelled the step, and each record's answer is read."""

    def explode(value: int) -> str:
        """Fail on an odd value."""
        if value % 2:
            msg = f"{value} is odd"
            raise RuntimeError(msg)
        return str(value)

    saver = InMemorySaver()
    failing = create_deep_agent(
        model=model(calls(("explode", {"value": 3}), ("explode", {"value": 4}), ("ls", {"path": "/"}))), tools=[explode], checkpointer=saver
    )

    async def run() -> None:
        with pytest.raises(RuntimeError, match="3 is odd"):
            await failing.ainvoke({"messages": "go"}, T1)
        errors = [task.error for task in (await failing.aget_state(T1)).tasks if task.error]
        assert errors == ["RuntimeError('3 is odd')"]
        for thread in ("t2", "t3"):
            answer = await create_deep_agent(model=model()).ainvoke({"messages": "hi"}, {"configurable": {"thread_id": thread}})
            assert answer["messages"][-1].text == "done 0"

    asyncio.run(run())
