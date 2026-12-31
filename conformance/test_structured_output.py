"""`response_format` paths that call back into Python. Each passes on upstream too."""

import asyncio

import pytest
from langchain.agents.structured_output import (
    MultipleStructuredOutputsError,
    ProviderStrategy,
    StructuredOutputValidationError,
    ToolStrategy,
)
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from deepagents.graph import create_deep_agent


class Answer(BaseModel):
    n: int


class Model(GenericFakeChatModel):
    bound: list = []

    def bind_tools(self, tools, **kwargs):
        self.bound.append(kwargs)
        return self


def calls(*args):
    return AIMessage(content="", tool_calls=[{"name": "Answer", "args": a, "id": f"c{i}-{len(args)}"} for i, a in enumerate(args)])


BAD = [calls({"n": "x"}), calls({"n": 1})]
TWICE = [calls({"n": 1}, {"n": 2}), calls({"n": 1})]


def run(replies, strategy, *, is_async=False):
    model = Model(messages=iter([reply.model_copy(deep=True) for reply in replies]))
    agent = create_deep_agent(model=model, response_format=strategy)
    state = {"messages": [("user", "go")]}
    return asyncio.run(agent.ainvoke(state)) if is_async else agent.invoke(state)


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize(("replies", "kind"), [(BAD, StructuredOutputValidationError), (TWICE, MultipleStructuredOutputsError)])
def test_a_function_words_the_retry(replies, kind, is_async):
    seen = []

    def handle(error):
        seen.append(type(error))
        return "again please"

    result = run(replies, ToolStrategy(Answer, handle_errors=handle), is_async=is_async)
    assert result["structured_response"] == Answer(n=1)
    assert seen == [kind]
    assert "again please" in [m.content for m in result["messages"]]


@pytest.mark.parametrize("handled", [StructuredOutputValidationError, (KeyError, StructuredOutputValidationError)])
def test_a_matching_class_or_tuple_retries(handled):
    assert run(BAD, ToolStrategy(Answer, handle_errors=handled))["structured_response"] == Answer(n=1)


@pytest.mark.parametrize("handled", [KeyError, (KeyError, TypeError)])
def test_another_class_or_tuple_raises(handled):
    with pytest.raises(StructuredOutputValidationError):
        run(BAD, ToolStrategy(Answer, handle_errors=handled))


def test_what_the_function_raises_comes_out():
    with pytest.raises(ZeroDivisionError):
        run(BAD, ToolStrategy(Answer, handle_errors=lambda _: 1 / 0))


def test_a_provider_dict_schema_is_named_response_format():
    schema = {"title": "MyT", "type": "object", "properties": {"n": {"type": "integer"}}}
    with pytest.raises(StructuredOutputValidationError) as raised:
        run([AIMessage(content="not json")], ProviderStrategy(schema))
    assert raised.value.tool_name == "response_format"
    assert "expected valid JSON for response_format," in str(raised.value)


def test_a_provider_strategy_binds_no_tool_choice():
    model = Model(messages=iter([AIMessage(content='{"n": 1}')]))
    create_deep_agent(model=model, response_format=ProviderStrategy(Answer)).invoke({"messages": [("user", "go")]})
    assert model.bound
    assert all("tool_choice" not in kwargs for kwargs in model.bound)
