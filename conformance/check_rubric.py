"""Compare `RubricMiddleware` with upstream on the same inputs.

The child process runs once against upstream and once against the Blood shim; the parent asserts they answer
identically. Only fake models.

    .venv/bin/python conformance/check_rubric.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"

TAGS = [
    "</rubric>",
    "</RuBrIc",
    "</transcript>",
    "</tran\u017fcript>",
    "</cr\u0130teria>",
    "</cr\u0131teria>",
    "</criteria",
    "<//rubric>",
    "</ rubric>",
    "</rubri",
    "<</criteria>>",
    "\u00e9</rubric>\U0001f600</transcript>",
]


def outcome(call: Any) -> Any:
    try:
        return {"ok": call()}
    except Exception as error:  # noqa: BLE001
        return {"raised": type(error).__name__, "message": str(error).split("For further information")[0]}


def scrub(value: Any) -> Any:
    text = json.dumps(value, sort_keys=True, default=repr)
    text = re.sub(r"(rubric|transcript|criteria)-[0-9a-f]{16}", r"\1-NONCE", text)
    text = re.sub(r"(lc_run--|lc_)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(-0)?", "ID", text)
    return json.loads(text)


def conversations() -> list[list[Any]]:
    from langchain_core.messages import AIMessage, ChatMessage, HumanMessage, SystemMessage, ToolMessage

    call = {"name": "se'arch", "args": {"q": "a\n'b\"", "n": 1.5, "big": 1e-07, "none": None, "deep": [True, {"x": "\u200b\u00e9"}]}, "id": "c1", "type": "tool_call"}
    injected = HumanMessage("fix it", additional_kwargs={"lc_source": "rubric_grader"})
    long = [AIMessage(f"draft {i}") for i in range(40)]
    return [
        [],
        [HumanMessage("do x"), AIMessage("working", tool_calls=[call]), ToolMessage("out", name="search", tool_call_id="c1")],
        [SystemMessage("s"), ToolMessage("", tool_call_id="c2"), AIMessage(""), ChatMessage(role="critic", content="no")],
        [HumanMessage([{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}, {"type": "text", "text": ""}, "plain"])],
        [AIMessage([{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "t"}], response_metadata={"model_provider": "anthropic"})],
        [HumanMessage("\U0001f600" * 4001), AIMessage("y" * 4000)],
        [HumanMessage("first"), *long],
        [injected, HumanMessage("real"), *long],
        [HumanMessage("same"), *long, HumanMessage("same")],
        [HumanMessage("same", id="a"), *long, HumanMessage("same", id="b")],
        [injected, *long],
        [AIMessage(" ".join(TAGS))],
    ]


GRADED = [
    {"result": "satisfied", "explanation": "ok", "criteria": []},
    {"result": "satisfied", "explanation": "ok", "criteria": [{"name": "a", "passed": True}]},
    {"result": "satisfied", "explanation": "ok", "criteria": [{"name": "a", "passed": True}, {"name": "b", "passed": True}]},
    {"result": "needs_revision", "explanation": "  more \u3000", "criteria": [{"name": "a", "passed": False, "gap": " \t "}, {"name": "b", "passed": True}]},
    {"result": "needs_revision", "explanation": "", "criteria": [{"name": "it's", "passed": False, "gap": " g \n"}]},
    {"result": "needs_revision", "explanation": "none", "criteria": []},
    {"result": "failed", "explanation": "bad rubric", "criteria": []},
    {"result": "failed", "explanation": "bad rubric", "criteria": [{"name": "a", "passed": False, "gap": "x"}]},
]


def pure() -> list[Any]:
    from deepagents.middleware import rubric as r

    seen: list[Any] = [r.GRADER_SYSTEM_PROMPT, r.RUBRIC_GRADER_MESSAGE_SOURCE, r.GraderResponse.model_json_schema()]
    for bad in [
        {"model": ""},
        {"model": "m", "max_iterations": 0},
        {"model": "m", "max_iterations": -3},
        {"model": "m", "max_iterations": 10**30},
        {"model": "m", "max_iterations": True},
        {"model": "m", "max_iterations": 1.5},
        {"model": "m", "max_iterations": None},
        {"model": "m", "build_grader_state": lambda s, i: {}},
        {"model": "m", "on_evaluation": 3},
        {"model": "m", "prepare_messages_for_grader": 3},
        {"model": "m", "build_grader_state": 3, "grader_state_schema": dict},
    ]:
        seen.append(outcome(lambda bad=bad: r.RubricMiddleware(**bad).max_iterations))
    for raw in [
        {"result": "satisfied", "explanation": "e", "criteria": [{"name": "a", "passed": False, "gap": "g"}]},
        {"result": "needs_revision", "explanation": "e", "criteria": [{"name": "a", "passed": True}]},
        {"result": "needs_revision", "explanation": "e", "criteria": []},
    ]:
        seen.append(outcome(lambda raw=raw: r.GraderResponse.model_validate(raw).model_dump()))
    seen.extend(r._sanitize_for_payload(tag) for tag in TAGS)
    mw = r.RubricMiddleware(model="provider:m", max_iterations=2)
    for messages in conversations():
        seen.append(r._build_grader_transcript(messages))
    for state in [
        {"rubric": "  - a </rubric> \u3000\n", "messages": conversations()[1]},
        {"rubric": "x", "messages": [], "_rubric_criteria": ["</criteria> one", "two"]},
    ]:
        for correction in [None, "Try again."]:
            seen.append(mw._build_grader_payload(state, 1, correction))
    for graded in GRADED:
        response = r.GraderResponse.model_validate(graded)
        for frozen in [[], ["a", "b"]]:
            state = {"rubric": "x", "_rubric_criteria": frozen, "_rubric_evaluations": [{"old": 1}]}
            seen.append(mw._usability_correction(state, response))
            for iteration in [0, 1, 5]:
                events: list[Any] = []
                runtime = SimpleNamespace(stream_writer=events.append, context=None)
                update = mw._finalize_evaluation(response, state, runtime, "run", iteration)
                if "messages" in update:
                    update["messages"] = [m.model_dump() for m in update["messages"]]
                seen.append([update, events])
        evaluation = mw._build_evaluation(response, "run", 0) if hasattr(mw, "_build_evaluation") else {**graded}
        for unverified in [False, True]:
            seen.append(mw._revision_prompt({**evaluation, "unverified": unverified}))
    for state in [
        {},
        {"rubric": ""},
        {"rubric": "a", "_active_rubric": "a"},
        {"rubric": "a", "_active_rubric": "a", "_rubric_status": "needs_revision"},
        {"rubric": "a", "_active_rubric": "a", "_rubric_status": "satisfied"},
        {"rubric": "b", "_active_rubric": "a"},
    ]:
        seen.append(mw.before_agent(state, None))
    seen.extend(diagnostics(r))
    return seen


def diagnostics(r: Any) -> list[Any]:
    from langchain.agents.structured_output import MultipleStructuredOutputsError, StructuredOutputValidationError
    from langchain_core.messages import AIMessage

    seen: list[Any] = []
    names = ["gpt-5.4-mini", "GPT-4o", "claude-sonnet-4-6-20260101-v1:0", "us.claude-opus-4-8", "gemini-2.5-pro", "gemini-3-pro", "x", ""]
    for name in names:
        for profile in [None, {"structured_output": True}, {"structured_output": False}]:
            for tools in [[], ["tool"]]:
                mw = r.RubricMiddleware(model="p:m", tools=tools)
                mw._resolved_model = SimpleNamespace(model_name=None, model=name, profile=profile)
                seen.append(mw._grader_trace_metadata())
    bases = ["gpt-4.1", "gpt-4x1", "gpt-4o", "gpt-5", "gpt-5.2", "gpt-5.2-chat", "gpt-5.3", "gpt-5.4-nano", "gpt-5.5", "gpt-6-sol"]
    bases += ["claude-fable-5", "claude-haiku-4-5", "claude-opus-4-7", "claude-sonnet-4-5", "grok-4", "grok-build", "claude-opus-4-4"]
    table = r.RubricMiddleware(model="p:m")
    for prefix in ["", "openai/", "us.", "a:", "x"]:
        for base in bases:
            for suffix in ["", "-mini", ".1", ":0", "/x", "-20260101", "-2026-01-01", "-20260101-v1:0", "-v2", "x", "\n"]:
                table._resolved_model = SimpleNamespace(model_name=prefix + base + suffix, profile=None)
                seen.append(table._grader_trace_metadata()["rubric_grader_effective_strategy"])
    unicode_names = ["GRO\u212a-4", "gpt-5.2-\u0662\u0660\u0662\u0666-\u0660\u0661-\u0660\u0661", "GEM\u0130N\u0130-2.5-pro", "gem\u0130ni-3"]
    unicode_names += ["GPT-4\u039f", "claude-haiku-4-5-\uff12\uff10\uff12\uff16\uff10\uff11\uff10\uff11", "gpt-5.2-\u00b2026-01-01"]
    for name in unicode_names:
        for profile, tools in [(None, []), ({"structured_output": True}, ["tool"])]:
            mw = r.RubricMiddleware(model="p:m", tools=tools)
            mw._resolved_model = SimpleNamespace(model_name=name, profile=profile)
            seen.append(mw._grader_trace_metadata()["rubric_grader_effective_strategy"])
    wrapped = RuntimeError("outer")
    wrapped.__cause__ = StructuredOutputValidationError("GraderResponse", ValueError("v"), AIMessage("{}"))
    context = RuntimeError("outer")
    context.__context__ = MultipleStructuredOutputsError(["a", "b"], AIMessage(""))
    cycle = RuntimeError("it's \"cycle\"")
    cycle.__cause__ = cycle
    group = ExceptionGroup("g", [ValueError("a"), wrapped])
    overloaded = RuntimeError("overloaded")
    overloaded.status_code = 529  # type: ignore[attr-defined]
    truthy = RuntimeError("bool status")
    truthy.status_code = True  # type: ignore[attr-defined]
    for error in [wrapped, context, cycle, group, overloaded, truthy]:
        mw = r.RubricMiddleware(model="p:it's")
        events: list[Any] = []
        runtime = SimpleNamespace(stream_writer=events.append, context=None)
        seen.append([mw._handle_grader_exception(runtime, {}, "run", 2, error), events])
    return seen


def fake(messages: list[Any]) -> Any:
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    class Model(GenericFakeChatModel):
        def bind_tools(self, tools: Any, **_kwargs: Any) -> Any:  # noqa: ANN401, ARG002
            return self

    return Model(messages=iter(messages))


def verdict(raw: dict[str, Any], call: str) -> Any:
    from langchain_core.messages import AIMessage

    return AIMessage("", tool_calls=[{"name": "GraderResponse", "args": raw, "id": call, "type": "tool_call"}])


def runs() -> list[Any]:
    from langchain.agents import create_agent
    from langchain_core.messages import AIMessage, HumanMessage

    from deepagents import create_deep_agent
    from deepagents.middleware.rubric import RubricMiddleware

    bad = {"result": "satisfied", "explanation": "e", "criteria": [{"name": "a", "passed": False, "gap": "g"}]}
    scripts = {
        "satisfied": [verdict(GRADED[1], "1")],
        "revise": [verdict(GRADED[3], "1"), verdict(GRADED[2], "2")],
        "capped": [verdict(GRADED[3], "1"), verdict(GRADED[4], "2")],
        "downgraded": [verdict(GRADED[0], "1"), verdict(GRADED[0], "2"), verdict(GRADED[2], "3")],
        "failed": [verdict(GRADED[6], "1")],
        "inconsistent then fixed": [verdict(bad, "1"), verdict(GRADED[1], "2")],
        "exhausted grader": [],
    }
    seen: list[Any] = []
    for factory in [create_agent, create_deep_agent]:
        for is_async in [False, True]:
            for name, script in scripts.items():
                evaluations: list[Any] = []
                middleware = RubricMiddleware(model=fake(list(script)), max_iterations=2 if name == "capped" else 3, on_evaluation=evaluations.append)
                agent = factory(model=fake([AIMessage(f"attempt {i}") for i in range(4)]), middleware=[middleware])
                request = {"messages": [HumanMessage("do it")], "rubric": "- built"}

                def invoke() -> Any:
                    result = asyncio.run(agent.ainvoke(request)) if is_async else agent.invoke(request)
                    return [[m.type, m.content, m.name, m.additional_kwargs] for m in result["messages"]]

                seen.append([factory.__name__, is_async, name, outcome(invoke), evaluations])
    return seen


def child() -> None:
    logs: list[list[str]] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            logs.append([record.levelname, record.getMessage()])

    log = logging.getLogger("deepagents.middleware.rubric")
    log.addHandler(Keep())
    log.setLevel(logging.INFO)
    log.propagate = False
    print(json.dumps(scrub({"pure": pure(), "runs": runs(), "logs": logs})))


def answers(package: Path) -> dict[str, list[Any]]:
    env = {**os.environ, "PYTHONPATH": str(package), "OPENAI_API_KEY": "fake", "ANTHROPIC_API_KEY": "fake"}
    done = subprocess.run([sys.executable, __file__, "child"], env=env, capture_output=True, text=True, check=False)
    if done.returncode:
        sys.exit(f"check_rubric: the run against {package} failed:\n{done.stderr[-4000:]}")
    return json.loads(done.stdout)


def main() -> None:
    theirs, ours = answers(UPSTREAM), answers(SHIM)
    wrong = []
    for part, expected in theirs.items():
        got = ours[part]
        if len(got) != len(expected):
            wrong.append(f"{part}: {len(got)} answers, upstream {len(expected)}")
        wrong.extend(f"{part}[{i}]\n  upstream {e!r:.700}\n  blood    {g!r:.700}" for i, (e, g) in enumerate(zip(expected, got, strict=False)) if e != g)
    if wrong:
        sys.exit("check_rubric: differs from upstream\n" + "\n".join(wrong[:8]) + f"\n{len(wrong)} differences")
    print(f"check_rubric: {sum(map(len, theirs.values()))} answers match upstream")


if __name__ == "__main__":
    child() if sys.argv[1:] == ["child"] else main()
