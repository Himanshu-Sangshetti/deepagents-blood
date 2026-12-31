"""Compare the small default middleware with upstream on the same inputs.

The child process runs once against upstream and once against the Blood shim; the parent asserts
they answer identically. No network calls: only fake or uninvoked model clients.

    .venv/bin/python conformance/check_small_middleware.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"


def clean(value: Any) -> Any:
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items() if not (key == "id" and isinstance(item, str) and item.startswith("lc_"))}
    return value


def unsupported_cases() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    blocks = [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        {"type": "image_url", "image_url": {"url": "https://x/y.png", "detail": "high"}},
        {"type": "input_audio", "input_audio": {"data": "AAAA", "format": "wav"}},
        {"type": "file", "file": {"file_data": "data:application/pdf;base64,AAAA", "filename": "a.pdf"}},
        {"type": "file", "file": {"file_id": "f1"}},
        {"type": "image_url", "image_url": "data:image/png;base64,AAAA"},
        {"type": "input_image", "image_url": "https://x/y.png"},
        {"type": "input_image", "image_url": "data:image/png;base64,AAAA", "detail": "high"},
        {"type": "input_file", "file_data": "data:application/pdf;base64,AAAA", "filename": "a.pdf"},
        {"type": "input_file", "file_id": "f1"},
        {"type": "input_file", "file_url": "https://x/y.pdf"},
        {"type": "image", "source_type": "url", "url": "https://x/a.png", "mime_type": "image/png"},
        {"type": "image", "source_type": "base64", "data": "AAAA", "mime_type": "image/png"},
        {"type": "image", "source_type": "id", "id": "f1"},
        {"type": "audio", "source_type": "base64", "data": "AAAA", "mime_type": "audio/wav"},
        {"type": "audio", "source_type": "url", "url": "https://x/a.wav", "mime_type": "audio/wav"},
        {"type": "audio", "source_type": "id", "id": "f1"},
        {"type": "file", "source_type": "base64", "data": "AAAA", "mime_type": "application/pdf"},
        {"type": "file", "source_type": "url", "url": "https://x/a.pdf", "mime_type": "application/pdf"},
        {"type": "file", "source_type": "id", "id": "f1"},
        {"type": "file", "source_type": "text", "text": "hello"},
        {"type": "file", "source_type": "text", "url": "https://x/a.txt", "mime_type": "text/plain"},
        {"type": "image", "source_type": "base64", "data": "AAAA", "mime_type": "image/png", "foo": 1, "extras": {"x": 2}, "id": "blk"},
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "AAAA"}, "title": "T"},
        {"type": "document", "source": {"type": "base64", "media_type": "text/plain", "data": "AAAA"}},
        {"type": "document", "source": {"type": "url", "url": "https://x/a.pdf"}, "title": "T"},
        {"type": "document", "source": {"type": "file", "file_id": "f1"}},
        {"type": "document", "source": {"type": "text", "data": "hi"}, "media_type": "text/plain"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}, "cache_control": {"type": "ephemeral"}},
        {"type": "image", "source": {"type": "url", "url": "https://x/a.png"}},
        {"type": "image", "source": {"type": "file", "file_id": "f1"}},
        {"type": "image", "source": {"type": "base64", "data": "AAAA"}},
        {"type": "thinking", "thinking": "hmm", "signature": "sig"},
        {"type": "input_file", "file_data": "not-a-data-uri", "file_url": "https://x/y.pdf"},
        {"type": "non_standard", "value": {"type": "image", "source_type": "base64", "data": "AAAA", "mime_type": "image/png"}},
        {"text": "hi"},
        {"document": {"format": "pdf", "source": {"bytes": "AAAA"}}},
        {"document": {"format": "txt", "source": {"text": "hi"}}},
        {"image": {"format": "png", "source": {"bytes": "AAAA"}}},
        {"type": "file_data", "file_uri": "https://x/a.pdf", "mime_type": "application/pdf"},
        {"type": "function_call", "name": "f", "args": {"q": 1}, "id": "c"},
        {"type": "executable_code", "executable_code": "x=1", "language": "python", "id": "c"},
        {"type": "code_execution_result", "outcome": 1, "code_execution_result": "ok", "tool_call_id": "c"},
        {"type": "code_execution_result", "outcome": True, "code_execution_result": "ok", "tool_call_id": "c"},
        {"type": "code_execution_result", "outcome": 1.0, "code_execution_result": "ok", "tool_call_id": "c"},
        {"type": "code_execution_result", "outcome": "1", "code_execution_result": "no", "tool_call_id": "c"},
        {"type": "code_execution_result", "outcome": None, "code_execution_result": "ok", "tool_call_id": "c"},
        {"type": "image_url", "image_url": {"url": ""}},
        {"type": "input_audio", "input_audio": {"data": "", "format": "wav"}},
        {"type": "audio", "source_type": "base64", "data": "AAAA", "id": "b"},
        {"type": "audio", "source_type": "base64", "data": "AAAA"},
        {"type": "file", "source_type": "base64", "data": "AAAA", "id": "b"},
        {"type": "file", "file": {"file_id": "", "file_data": "data:application/pdf;base64,AAAA"}},
        {"type": "file", "file": {"file_id": None, "file_data": "data:application/pdf;base64,AAAA"}},
        {"type": "file", "source_type": "id", "id": "f1", "mime_type": "application/pdf", "x": 1},
        {"type": "file", "source_type": "id", "id": ""},
        {"type": "file", "source_type": "url", "url": "", "id": "b"},
        {"type": "image", "source_type": "base64", "data": "", "id": "b"},
        {"type": "image", "source_type": "base64", "data": "", "mime_type": "image/png"},
        {"type": "file", "source_type": "text", "text": "hi", "id": "b", "mime_type": "text/plain", "x": 1},
        {"document": {"format": "pdf", "source": {"bytes": "AAAA"}}},
        {"document": {"format": "txt", "source": {"text": "hi"}}},
        {"image": {"format": "png", "source": {"bytes": "AAAA"}}},
    ]
    marker = {"type": "file", "base64": "AAAA", "mime_type": "application/pdf"}
    profiles = [
        ("reject", {"image_inputs": False, "audio_inputs": False, "pdf_inputs": False}),
        ("keep-image", {"image_inputs": True, "audio_inputs": False, "pdf_inputs": False}),
    ]
    cases = []
    for profile_name, profile in profiles:
        for index, block in enumerate(blocks):
            content = [block] if profile_name == "reject" else [block, marker]
            cases.append((f"{profile_name}-{index}", {"profile": profile}, {"content": content}))
    return cases


def unsupported_output(mode: str) -> list[Any]:
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import HumanMessage
    from deepagents.middleware.unsupported_content import UnsupportedContentMiddleware

    outputs = []
    for name, profile, data in unsupported_cases():
        class Model:
            pass

        model = Model()
        model.profile = profile["profile"]
        request = ModelRequest(model=model, messages=[HumanMessage(content=data["content"])])
        seen = []

        def handler(req: Any) -> Any:
            seen.append(req)
            from langchain_core.messages import AIMessage

            return AIMessage("ok")

        try:
            UnsupportedContentMiddleware().wrap_model_call(request, handler)
            outputs.append({"case": name, "content": clean(seen[0].messages[0].content)})
        except Exception as error:  # noqa: BLE001  # Compare upstream's and Blood's validation errors.
            outputs.append({"case": name, "error": type(error).__name__, "message": str(error)})
    return outputs


def accepted_openai_payload(mode: str) -> Any:
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_openai import ChatOpenAI
    from deepagents.middleware.unsupported_content import UnsupportedContentMiddleware

    model = ChatOpenAI(model="gpt-4o", api_key="fake", profile={"image_inputs": True, "pdf_inputs": False})
    content = [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        {"type": "file", "file": {"file_data": "data:application/pdf;base64,AAAA", "filename": "a.pdf"}},
    ]
    request = ModelRequest(model=model, messages=[HumanMessage(content=content)])
    seen = []

    def handler(req: Any) -> Any:
        seen.append(req)
        return AIMessage("ok")

    UnsupportedContentMiddleware().wrap_model_call(request, handler)
    payload = model._get_request_payload(seen[0].messages)  # noqa: SLF001  # What the provider would receive.
    return clean(payload.get("messages"))


def prompt_caching_output(mode: str) -> list[Any]:
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langchain_openai import ChatOpenAI
    from deepagents.middleware._prompt_caching import append_prompt_caching_middleware

    stack = []
    append_prompt_caching_middleware(stack)
    caching = next(middleware for middleware in stack if middleware.name == "OpenAIPromptCachingMiddleware")
    outputs = []
    for name, kwargs, model_name in [
        ("kwargs-anthropic", {"model": "anthropic/claude"}, "gpt-x"),
        ("kwargs-openai", {"model": "openai/gpt"}, "anthropic/claude"),
        ("no-kwargs-anthropic", {}, "anthropic/claude"),
        ("no-kwargs-openai", {}, "openai/gpt"),
    ]:
        model = ChatOpenAI(model=model_name, base_url="https://gateway.smith.langchain.com/v1", api_key="fake", use_responses_api=True)
        model.model_kwargs = dict(kwargs)
        request = ModelRequest(model=model, messages=[])
        seen = []

        def handler(req: Any) -> Any:
            seen.append(req.model_settings)
            return AIMessage("ok")

        caching.wrap_model_call(request, handler)
        outputs.append({"case": name, "settings": clean(seen[0])})
    return outputs


def refusal_output(mode: str) -> list[Any]:
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.exceptions import ModelRefusalError
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from deepagents import create_deep_agent

    cases = [
        ("google-str", AIMessage(content="", response_metadata={"model_provider": "google_genai", "finish_reason": "SAFETY", "finish_message": "blocked"})),
        ("google-enum", AIMessage(content="", response_metadata={"model_provider": "google_genai", "finish_reason": "FinishReason.SAFETY", "finish_message": "blocked"})),
        ("google-feedback", AIMessage(content="", response_metadata={"model_provider": "google_genai", "prompt_feedback": {"block_reason": "PROHIBITED_CONTENT"}})),
        ("openai-block", AIMessage(content=[{"type": "refusal", "refusal": "Nope", "category": "cyber"}], response_metadata={"model_provider": "openai"})),
        ("openai-extras", AIMessage(content=[{"type": "refusal", "refusal": "Nope", "category": "cyber", "extras": {"a": 1}}], response_metadata={"model_provider": "openai"})),
        ("openai-string", AIMessage(content="", response_metadata={"model_provider": "openai"}, additional_kwargs={"refusal": "no"})),
        ("anthropic-block", AIMessage(content=[{"type": "refusal", "refusal": "no", "extras": {"category": "cyber"}}], response_metadata={"model_provider": "anthropic"})),
        ("anthropic-stop", AIMessage(content="", response_metadata={"model_provider": "anthropic", "stop_reason": "refusal", "stop_details": {"category": "cyber", "explanation": "no"}})),
    ]
    replacements = [type(name, (AgentMiddleware,), {})() for name in ("FilesystemMiddleware", "SubAgentMiddleware", "SummarizationMiddleware")]
    outputs = []
    for name, reply in cases:
        class Model(GenericFakeChatModel):
            profile: dict[str, Any] = {"image_inputs": True}

            def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
                return self

            def bind(self, **kwargs: Any) -> Any:
                return self

            def invoke(self, messages: Any) -> Any:
                return reply

            async def ainvoke(self, messages: Any) -> Any:
                return reply

        agent = create_deep_agent(model=Model(messages=iter([])), middleware=replacements)
        try:
            agent.invoke({"messages": ["hi"]})
            outputs.append({"case": name, "error": None})
        except ModelRefusalError as error:
            raw = error.raw_message
            outputs.append(
                {
                    "case": name,
                    "error": type(error).__name__,
                    "message": str(error),
                    "raw_type": type(raw).__name__ if raw is not None else None,
                    "raw_content": clean(raw.content) if raw is not None else None,
                    "raw_metadata": clean(raw.response_metadata) if raw is not None else None,
                    "raw_kwargs": clean(raw.additional_kwargs) if raw is not None else None,
                    "raw_blocks": clean(raw.content_blocks) if raw is not None else None,
                }
            )
    return outputs


def tool_disclosure_output(mode: str) -> list[Any]:
    from langchain_anthropic import ChatAnthropic
    from langchain_core.messages import HumanMessage
    from langchain_core.tools import tool
    from langchain_openai import ChatOpenAI

    @tool(
        extras={
            "input_examples": [{"q": "x"}],
            "allowed_callers": ["direct"],
            "eager_input_streaming": True,
            "defer_loading": True,
            "cache_control": {"type": "ephemeral"},
            "other": 1,
        }
    )
    def lookup(q: str) -> str:
        """Find q."""
        return q

    models = [
        ("anthropic", ChatAnthropic(model_name="claude-sonnet-4-6", anthropic_api_key="fake", profile={"mid_conversation_tools": True})),
        ("openai", ChatOpenAI(model="gpt-4o", api_key="fake", profile={"mid_conversation_tools": True})),
    ]
    outputs = []
    for name, model in models:
        if mode == "upstream":
            from langchain.agents.middleware.types import ModelRequest
            from deepagents.middleware._tool_disclosure import ToolDisclosure, disclose_tools

            request = ModelRequest(model=model, messages=[HumanMessage("go")], tools=[])
            disclosure = ToolDisclosure(added={"lookup": lookup}, anchors={"lookup": 0})
            result = disclose_tools(request, disclosure)
            blocks = result.messages[-1].content
        else:
            from deepagents import _blood
            from deepagents._agent import Wire
            from langchain.agents.middleware.types import ModelRequest

            wire = Wire(_blood.Host())
            facts = wire.model_facts(model)
            spec = wire.tool(lookup)
            request = {
                "model": None,
                "model_facts": facts,
                "system": None,
                "messages": [wire.dump(HumanMessage("go"))],
                "tools": [],
                "settings": None,
            }
            answer = _blood.call(
                "middleware.tool_disclosure.disclose",
                request=request,
                deferred=[],
                added=[spec],
                anchors=[{"name": "lookup", "anchor": 0}],
            )
            blocks = answer["request"]["messages"][-1]["content"]
        outputs.append({"case": name, "blocks": clean(blocks)})
    return outputs


def scenarios(mode: str) -> dict[str, Any]:
    return {
        "unsupported": unsupported_output(mode),
        "accepted_payload": accepted_openai_payload(mode),
        "prompt_caching": prompt_caching_output(mode),
        "refusal": refusal_output(mode),
        "tool_disclosure": tool_disclosure_output(mode),
    }


def child() -> int:
    mode = os.environ["SMALL_MIDDLEWARE_MODE"]
    print(json.dumps(scenarios(mode), sort_keys=True))
    return 0


def parent() -> int:
    outputs = {}
    for mode, package in (("upstream", UPSTREAM), ("shim", SHIM)):
        env = {**os.environ, "SMALL_MIDDLEWARE_MODE": mode, "PYTHONPATH": str(package)}
        result = subprocess.run([sys.executable, __file__], cwd=REPO, env=env, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            sys.stderr.write(result.stderr)
            sys.exit(f"small-middleware: {mode} failed")
        outputs[mode] = json.loads(result.stdout)
    if outputs["upstream"] != outputs["shim"]:
        for key in outputs["upstream"]:
            if outputs["upstream"][key] != outputs["shim"][key]:
                print(f"small-middleware: {key} differs")
                print("upstream:", json.dumps(outputs["upstream"][key], sort_keys=True))
                print("shim:", json.dumps(outputs["shim"][key], sort_keys=True))
        return 1
    print("small-middleware: ok")
    return 0


if __name__ == "__main__":
    sys.exit(child() if "SMALL_MIDDLEWARE_MODE" in os.environ else parent())
