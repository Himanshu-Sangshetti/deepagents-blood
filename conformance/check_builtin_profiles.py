"""Compare the built-in profiles, `_models` and the Nemotron middleware with upstream on the same inputs.

The child process runs once against upstream and once against the Blood shim; the parent asserts they answer
identically. No network calls and no model.

    .venv/bin/python conformance/check_builtin_profiles.py
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"

USER_TEXTS = [
    "What is the current incident?",
    "What service is affected by the current incident and which team owns that service?",
    "Summarize my data and report every Monday at 9am.",
    "Send me a daily brief of the current repository.",
    "Improve how we respond to customer support tickets.",
    "Analyze the data in sales.csv",
    "Read the entirety of summarization.py, 500 lines at a time.",
    "Open /var/log/app.log and review the transcript",
    "Which service has the most firing alerts?",
    "Now move on to a new task: inspect notes.md",
    "Do the same for another file b.txt",
    "Look up the owner then email them the summary",
    "Yes, go ahead and cancel it now",
    "Please cancel my booking",
    "Reply with exactly: ship it",
    "Answer with the single word done",
    "Respond with OK only.",
    "respond with [x] only",
    "Create release v2.3.1 titled 'Winter'",
    "I want to book a flight",
    "éread the fileé",
    "RÉSUMÉ each week",
    "What?\n- how?\nwhich? where?",
    "",
]
FINAL_TEXTS = [
    "Done.",
    "All set!",
    "ship it",
    "done",
    "OK",
    "What day/time and timezone should I use, and how often?",
    "Which data source should I use? What folders? How should I deliver it?",
    "The current incident affects service 8514.",
    "It is 90210 in that team.",
    "Where should I send it?",
    "What is your product?",
    "What goal or metric matters?",
    "I released V2.3.1 named winter.",
    "<think>hidden</think>Visible answer",
    "   ",
]
TOOL_NAMES = [
    "ls", "read_file", "write_file", "grep", "glob", "execute", "compact_conversation",
    "get_current_incident_id", "get_incident_service", "get_service_team", "get_service_name",
    "get_team_title", "create_release", "sendEmail", "postHTTPMessage", "getCharge", "cancel_booking",
    "github_lookup_issue", "XMLUpdate", "UPDATE", "__x", "search_archive",
]
TOOL_RESULTS = [
    "41017", "8514", "90210", "007", "No files found", "no matches found", "Error: nope", "", "   ",
    '{"status": "ok", "amount": 12, "nested": {"b": [1, 2], "a": null}}', "[1, 2, 3]", "true", "null",
    "line\n\n  spaced   out", "x" * 600, '"quoted"', "ünïcode ☃",
]
CONTENT = [
    "<function=read_file><parameter name=file_path>/a</parameter></function>",
    "before <function=\"ls\"></function></tool_call> after",
    "<function><name>grep</name><parameter name='pattern'> x </parameter></function>",
    "<function>\n<name=glob>\n<parameter>pattern: *.py</parameter>\n</function></tool_call>",
    '{"tool": "bash", "cmd": "ls -l"}',
    'text {"tool": "read_file", "args": {"file_path": "/b"}} more',
    '{"tool": "unknown"}',
    "<think>a</think>\n<think> b </think> answer",
    "<THINK x=1>c</THINK>",
    "no calls here",
    "</think> only",
]


def conversations() -> list[list[tuple[str, Any]]]:
    rng = random.Random(20261231)
    out = []
    for _ in range(700):
        items: list[tuple[str, Any]] = []
        calls = 0
        for _turn in range(rng.randint(1, 3)):
            items.append(("human", rng.choice(USER_TEXTS)))
            repeated = rng.choice(TOOL_NAMES)
            for _step in range(rng.choice([0, 1, 1, 2, 3, 4, 17])):
                name = repeated if rng.random() < 0.4 else rng.choice(TOOL_NAMES)
                args: dict[str, Any] = {}
                for key in ("incident_id", "service_id", "team_id"):
                    if rng.random() < 0.3:
                        args[key] = rng.choice([41017, "41017", 8514, "x", 90210])
                if rng.random() < 0.3:
                    args[rng.choice(["title", "subject", "version"])] = rng.choice(["Winter", "v2.3.1", "ab", "release v1.2-rc"])
                calls += 1
                items.append(("call", (name, args, f"c{calls}")))
                if rng.random() < 0.9:
                    items.append(("result", (rng.choice(TOOL_RESULTS), f"c{calls}")))
            if rng.random() < 0.8:
                items.append(("answer", rng.choice(FINAL_TEXTS)))
        cut = rng.randint(1, len(items)) if rng.random() < 0.4 else len(items)
        out.append(items[:cut])
    return out


def messages_of(items: list[tuple[str, Any]]) -> list[Any]:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    messages = []
    for kind, value in items:
        if kind == "human":
            messages.append(HumanMessage(value))
        elif kind == "answer":
            messages.append(AIMessage(value))
        elif kind == "call":
            name, args, call_id = value
            messages.append(AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}]))
        else:
            messages.append(ToolMessage(content=value[0], tool_call_id=value[1]))
    return messages


class Request(SimpleNamespace):
    def override(self, **kwargs: Any) -> Request:
        return Request(**{**self.__dict__, **kwargs})


def shown(value: Any) -> Any:
    """A JSON picture of a result, without the ids that are random."""
    from langchain_core.messages import BaseMessage

    if isinstance(value, BaseMessage):
        data = {"type": value.type, "content": value.content, "name": value.name, "kwargs": dict(value.additional_kwargs)}
        if getattr(value, "tool_calls", None):
            data["tool_calls"] = [{"name": c["name"], "args": c["args"]} for c in value.tool_calls]
            data["kwargs"].pop("tool_calls", None)
            data["has_openai_calls"] = "tool_calls" in value.additional_kwargs
        data["metadata"] = value.response_metadata
        return shown(data)
    if isinstance(value, dict):
        return {k: shown(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [shown(v) for v in value]
    return value


def outcome(function: Any, *args: Any) -> Any:
    try:
        return shown(function(*args))
    except Exception as error:  # noqa: BLE001
        return f"{type(error).__name__}: {error}"


def middleware_output() -> list[Any]:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from deepagents.profiles.harness import _nvidia_nemotron_3_ultra as nemotron

    budget = nemotron.NemotronProgressBudgetMiddleware()
    policy = nemotron.NemotronPolicyNudgeMiddleware()
    followup = nemotron.FollowupDisciplineMiddleware()
    entity = nemotron.EntityResolutionGuardMiddleware()
    final = nemotron.FinalAnswerGuardMiddleware()
    out: list[Any] = []
    for index, items in enumerate(conversations()):
        messages = messages_of(items)
        state = {"messages": messages}
        tools = [{"name": n} for n in random.Random(index).sample(TOOL_NAMES, 6)]
        request = Request(state=state, messages=messages, tools=tools)
        out.append(
            [
                outcome(budget.wrap_model_call, request, lambda _r: "called"),
                outcome(policy.wrap_model_call, request, lambda r: r.messages[len(messages) :]),
                outcome(policy.before_model, state, None),
                outcome(followup.after_agent, state, None),
                outcome(entity.before_model, state, None),
                outcome(entity.after_agent, state, None),
                outcome(final.after_agent, state, None),
            ]
        )

    shim = nemotron.NemotronToolCallShim()
    notice = nemotron.ReadFileContinuationNoticeMiddleware()
    reads = [
        "@@ lines 1-500 of 900 @@\nx",
        "[note]\n@@ lines 3-7 @@\na",
        "[a]\n[b]\n[c]\n@@ lines 1-900 @@",
        "  1  a\n  2  b\n  2.1  c\n3\td",
        "Error: no",
        "",
    ]
    for name in ["read_file", "write_file", "delete", "ls"]:
        for args in [{}, {"path": "/a"}, {"file_path": "/a", "path": "/b"}, {"limit": 2}, {"limit": "3", "offset": "x"}, {"limit": 0, "offset": 4.5}]:
            for content in reads:
                request = Request(tool_call={"name": name, "args": args, "id": "c"})
                seen: list[Any] = []

                def run(r: Request, content: str = content, seen: list[Any] = seen) -> ToolMessage:
                    seen.append(r.tool_call["args"])
                    return ToolMessage(content=content, tool_call_id="c")

                out.append([outcome(shim.wrap_tool_call, request, run), seen, outcome(notice.wrap_tool_call, request, run)])

    parser = nemotron.NemotronTextToolCallParser()
    cleanup = nemotron.NemotronReasoningTagCleanupMiddleware()
    compat = nemotron.ChatNVIDIAMessageCompatibilityMiddleware()
    offered = [[], [{"name": "read_file"}, {"name": "ls"}, {"name": "grep"}, {"name": "glob"}, {"name": "execute"}]]
    for content in CONTENT:
        for tools in offered:
            for given in [content, [{"type": "text", "text": content}]]:
                request = Request(tools=tools)
                for middleware in (parser, cleanup):
                    out.append(outcome(middleware.wrap_model_call, request, lambda _r, given=given: AIMessage(content=given)))
    for message in [
        HumanMessage("h"),
        AIMessage(content="a", name="n"),
        AIMessage(content="", tool_calls=[{"name": "ls", "args": {}, "id": "1", "type": "tool_call"}]),
        ToolMessage(content="r", tool_call_id="1", name="ls"),
        ToolMessage(content="r", tool_call_id="1"),
    ]:
        out.append(outcome(compat.wrap_model_call, Request(messages=[message]), lambda r: r.messages))
    out.extend(
        [name, nemotron._tool_name_is_domain(name), nemotron._tool_name_is_mutation(name)]
        for name in [*TOOL_NAMES, "", "v2Update", "HTTPPost", "aB", "A_delete", "delete_all", "getAndDelete", "éUpdate"]
    )
    return out


def profile_output() -> list[Any]:
    from deepagents._models import get_model_identifier, is_bedrock_model, model_matches_spec
    from deepagents.profiles.harness.harness_profiles import _get_harness_profile
    from deepagents.profiles.provider.provider_profiles import apply_provider_profile

    out: list[Any] = []
    specs = [
        "anthropic:claude-opus-4-7", "anthropic:claude-sonnet-4-6", "anthropic:claude-haiku-4-5", "openai:gpt-5.1-codex",
        "openai:gpt-6.1-sol", "fireworks:accounts/fireworks/models/kimi-k3p1-pro", "nvidia:nvidia/nemotron-3-ultra-550b-a55b",
        "nebius:nvidia/Nemotron-3-Ultra-550b-a55b", "openai:gpt-5", "openrouter:x", "nvidia:y", "nothing",
    ]
    for spec in specs:
        profile = _get_harness_profile(spec)
        if profile is not None:
            sub = profile.general_purpose_subagent
            out.append(
                [
                    spec,
                    profile.base_system_prompt,
                    profile.system_prompt_suffix,
                    dict(profile.tool_description_overrides),
                    None if sub is None else [sub.enabled, sub.description, sub.system_prompt],
                    [m.name for m in profile.materialize_extra_middleware()],
                ]
            )
        else:
            out.append([spec, None])
        out.append(outcome(apply_provider_profile, spec, {"temperature": 0.5, "app_title": "mine"}))
    models = ["us.amazon.nova-pro", "bedrock:x", "Amazon-Bedrock:x", "openai:gpt-5", "amazon.nova-", "x", ":"]
    out.extend(is_bedrock_model(m) for m in models)
    for provider in ["openai", "azure", "mistral", "Azure-OpenAI", None]:
        model = SimpleNamespace(model_name="a:b", _get_ls_params=lambda provider=provider: {"ls_provider": provider})
        out.append(get_model_identifier(model))
        out.extend(model_matches_spec(model, spec) for spec in ["a:b", "openai:a:b", "azure_openai:a:b", "mistralai:a:b", "a", "openai:x"])
    return out


def main() -> None:
    mode = os.environ.get("BUILTIN_CHECK_MODE")
    if mode:
        print(json.dumps({"profiles": profile_output(), "middleware": middleware_output()}, sort_keys=True))
        return
    answers = {}
    for mode, package in (("upstream", UPSTREAM), ("blood", SHIM)):
        env = {**os.environ, "BUILTIN_CHECK_MODE": mode, "PYTHONPATH": str(package)}
        result = subprocess.run([sys.executable, __file__], cwd=REPO, env=env, capture_output=True, text=True, check=False)
        if result.returncode:
            sys.exit(f"check_builtin_profiles: {mode} failed:\n{result.stderr[-4000:]}")
        answers[mode] = json.loads(result.stdout.splitlines()[-1])
    total = 0
    bad = []
    for section, expected in answers["upstream"].items():
        got = answers["blood"][section]
        assert len(expected) == len(got), section
        total += len(expected)
        bad += [(section, i, a, b) for i, (a, b) in enumerate(zip(expected, got, strict=True)) if a != b]
    if bad:
        for section, i, a, b in bad[:4]:
            a, b = json.dumps(a), json.dumps(b)
            at = next((k for k, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
            print(f"{section}[{i}]\n  upstream: ...{a[max(0, at - 150) : at + 200]}\n  blood:    ...{b[max(0, at - 150) : at + 200]}")
        sys.exit(f"check_builtin_profiles: {len(bad)} of {total} differ")
    print(f"check_builtin_profiles: {total} cases match upstream")


if __name__ == "__main__":
    main()
