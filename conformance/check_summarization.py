"""Upstream's `SummarizationMiddleware` and ours on the same conversations, which upstream's tests hold few of.

Each side runs in a process of its own and prints what it sent to the model and the backend; they must agree.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parent / ".upstream/repo/libs/deepagents"
CASES = 80


def normal(value: Any) -> Any:
    text = json.dumps(value, ensure_ascii=False, default=repr, sort_keys=True)
    text = re.sub(r"session_[0-9a-f]{32}", "session_X", text)
    text = re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", "NOW", text)
    text = re.sub(r"lc_[0-9a-f-]{36}", "lc_X", text)
    text = re.sub(r"unknown-[0-9a-f]{8}", "unknown-X", text)
    text = re.sub(r'"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}"', '"UUID"', text)
    return json.loads(text)


TEXTS = [
    "",
    "hi",
    "a < b && c > d",
    "say \"x\" and 'y'\n\ttab\rcr",
    "héllo ✓ 𝄞 中文",
    "line one\nline two\r\nline three\u2028four",
    "{braces} $dollar \\ back",
    "word " * 300,
    "\n".join(f"row {i}" for i in range(40)),
    "x" * 1500,
]
BLOCKS = [
    {"type": "text", "text": "block <text>"},
    {"type": "image", "url": "https://example.com/a.png?x=1&y=\"2\""},
    {"type": "image", "base64": "aGVsbG8=", "mime_type": "image/png"},
    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,d29ybGQ="}},
    {"type": "image_url", "image_url": {"url": "https://example.com/b.gif"}},
    {"type": "file", "url": "data:application/pdf;base64,cGRm", "mime_type": "application/pdf"},
    {"type": "audio", "url": "data:audio/wav,%52%49abc"},
    {"type": "image", "url": "data:image/svg+xml,<svg a='1'/>"},
    {"type": "video", "base64": "bad", "mime_type": "video/mp4"},
    {"type": "reasoning", "reasoning": "because <so>"},
    {"type": "thinking", "thinking": "hmm", "signature": "s"},
    {"type": "weird", "value": [1, 2.5, None, True]},
    {"type": "server_tool_call", "id": "s1", "name": "search", "args": {"q": "é" * 600}},
    {"type": "server_tool_result", "tool_call_id": "s1", "status": "success", "output": [{"a": "é<"}]},
    {"type": "text-plain", "text": "p" * 600},
    {"type": "audio", "base64": "aGk=", "mime_type": "audio/mp4"},
    {"type": "file", "base64": "PGEvPg==", "mime_type": "application/xml"},
    {"type": "video", "base64": "aGk=", "mime_type": "video/ogg"},
    {"type": "audio", "base64": "aGk=", "mime_type": "audio/wav"},
    {"type": "file", "file": {"file_id": "f1", "filename": "a.pdf"}},
    {"type": "image", "source": {"type": "base64", "data": "aGk=", "media_type": "image/png"}},
    {"type": "tool_use", "id": "call.0/0", "name": "search", "input": {"q": 1}},
    {"type": "refusal", "refusal": "no"},
]


def conversation(rng: random.Random) -> list[Any]:
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

    def content() -> Any:
        if rng.random() < 0.7:
            return rng.choice(TEXTS)
        return [rng.choice([*BLOCKS, "bare string"]) for _ in range(rng.randint(1, 4))]

    out: list[Any] = []
    if rng.random() < 0.15:
        out.append(SystemMessage(content="system first", id="sys"))
    for turn in range(rng.randint(1, 7)):
        out.append(HumanMessage(content=content(), id=f"h{turn}"))
        if rng.random() < 0.6:
            calls = [
                {
                    "id": f"call.{turn}/{i}" + ("y" * 70 if rng.random() < 0.1 else ""),
                    "name": rng.choice(["write_file", "edit_file", "read_file", "search"]),
                    "args": {"file_path": f"/f{i}", "content": rng.choice(TEXTS), "n": i, "deep": {"k": ["é", 1.5]}},
                }
                for i in range(rng.randint(1, 3))
            ]
            metadata = {"model_provider": rng.choice(["anthropic", "openai", "test"]), "model_name": "claude-x"}
            usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": rng.choice([10, 500, 5000, 100000])}
            out.append(
                AIMessage(
                    content=content(),
                    tool_calls=calls,
                    id=f"a{turn}",
                    response_metadata=(metadata if rng.random() < 0.6 else {})
                    | ({"output_version": "v1"} if rng.random() < 0.05 else {}),
                    additional_kwargs={"reasoning_content": "thought <it>"} if rng.random() < 0.1 else {},
                    usage_metadata=usage if rng.random() < 0.5 else None,
                )
            )
            out += [
                ToolMessage(content=content(), tool_call_id=c["id"], id=f"t{turn}-{i}", name=c["name"])
                for i, c in enumerate(calls)
            ]
        else:
            out.append(AIMessage(content=content(), id=f"a{turn}"))
    return out


def dump(message: Any) -> dict[str, Any]:
    data = message.model_dump()
    return {k: v for k, v in data.items() if v not in (None, [], {}, "")}


def settings(rng: random.Random) -> dict[str, Any]:
    out: dict[str, Any] = {
        "trigger": rng.choice(
            [("messages", 2), ("tokens", 50), ("tokens", 3000), ("fraction", 0.3), {"messages": 3, "tokens": 100}]
        ),
        "keep": rng.choice([("messages", 1), ("messages", 4), ("tokens", 40), ("tokens", 800), ("fraction", 0.1)]),
        "trim_tokens_to_summarize": rng.choice([None, 20, 150, 4000]),
    }
    if rng.random() < 0.4:
        out["truncate_args_settings"] = {
            "trigger": rng.choice([("messages", 2), ("tokens", 100), ("fraction", 0.01)]),
            "keep": rng.choice([("messages", 2), ("tokens", 200), ("fraction", 0.05)]),
            "max_length": rng.choice([5, 100]),
        }
    return out


def run_case(seed: int) -> dict[str, Any]:
    from langchain.agents.middleware.types import ExtendedModelResponse, ModelRequest, ModelResponse
    from langchain_core.exceptions import ContextOverflowError
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langchain_core.messages import AIMessage, SystemMessage
    from langgraph.runtime import Runtime

    from deepagents.backends.protocol import BackendProtocol, EditResult, FileDownloadResponse, FileUploadResponse, WriteResult
    from deepagents.middleware.summarization import SummarizationMiddleware

    rng = random.Random(seed)
    seen: dict[str, Any] = {"prompts": [], "sent": [], "files": {}, "uploads": [], "warnings": []}

    class Model(FakeListChatModel):
        def _call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
            seen["prompts"].append(messages[0].content)
            run = args[1] if len(args) > 1 else kwargs.get("run_manager")
            metadata = dict(getattr(run, "metadata", None) or {})
            seen["tagged"] = {k: metadata[k] for k in ("lc_source", "lc_internal_call") if k in metadata}
            seen["tagged"]["lc_internal_call"] = "lc_internal_call" in seen["tagged"]
            return "  the summary <ok>  "

    class Backend(BackendProtocol):
        def write(self, path: str, content: str) -> WriteResult:
            seen["files"][path] = content
            return WriteResult(path=path)

        def edit(self, path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:  # noqa: FBT001, FBT002
            seen["files"][path] = new_string
            return EditResult(path=path, occurrences=1)

        def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
            return [FileDownloadResponse(path=p, content=seen["files"].get(p, "old\n").encode()) for p in paths]

        def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
            seen["uploads"] += [(p, repr(c)) for p, c in files]
            return [FileUploadResponse(path=p) for p, _ in files]

    model = Model(responses=["unused"], profile={"max_input_tokens": rng.choice([400, 3000, 100000])})
    middleware = SummarizationMiddleware(model=model, backend=Backend(), **settings(rng))
    messages = conversation(rng)
    state: dict[str, Any] = {"messages": messages}
    if rng.random() < 0.3:
        state["_summarization_session_id"] = "kept"
    if rng.random() < 0.25 and len(messages) > 3:
        state["_summarization_event"] = {
            "cutoff_index": 2,
            "cutoff_message_id": messages[rng.randint(1, 3)].id if rng.random() < 0.5 else None,
            "summary_message": middleware._apply_event_to_messages([], None) or messages[0],
            "file_path": None,
            "created_at_index": 3,
        }
    request = ModelRequest(
        model=model,
        messages=messages,
        system_message=SystemMessage(content="be brief") if rng.random() < 0.5 else None,
        tools=[{"name": "t", "description": "é tool", "parameters": {"type": "object"}}] if rng.random() < 0.5 else [],
        model_settings={"max_tokens": rng.choice([10, 100000])} if rng.random() < 0.3 else {},
        state=state,
        runtime=Runtime(),
    )
    overflows = [rng.random() < 0.25, rng.random() < 0.1]

    def handler(current: Any) -> Any:
        seen["sent"].append([dump(m) for m in current.messages])
        if len(seen["sent"]) <= 2 and overflows[len(seen["sent"]) - 1]:
            raise ContextOverflowError("too long")
        return ModelResponse(result=[AIMessage(content="reply", id="reply")])

    async def ahandler(current: Any) -> Any:
        return handler(current)

    use_async = rng.random() < 0.3
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            if use_async:
                result = asyncio.run(middleware.awrap_model_call(request, ahandler))
            else:
                result = middleware.wrap_model_call(request, handler)
        except Exception as error:  # noqa: BLE001
            seen["raised"] = [type(error).__name__, str(error)]
        else:
            if isinstance(result, ExtendedModelResponse):
                update = result.command.update
                if event := update.get("_summarization_event"):
                    update = update | {"_summarization_event": event | {"summary_message": dump(event["summary_message"])}}
                if "messages" in update:
                    update = update | {"messages": [dump(m) for m in update["messages"]]}
                seen["update"] = update
    seen["warnings"] = sorted(str(w.message) for w in caught if "offload" in str(w.message).lower())
    seen["tokens"] = middleware._count_tokens(messages, request.system_message, request.tools)
    return normal(seen)


def emit() -> None:
    print(json.dumps([run_case(seed) for seed in range(CASES)]))


def results(package: Path) -> list[dict[str, Any]]:
    env = {**os.environ, "PYTHONPATH": str(package), "PYTHONDONTWRITEBYTECODE": "1"}
    run = subprocess.run([sys.executable, __file__, "emit"], env=env, capture_output=True, text=True, check=False)
    if run.returncode:
        sys.exit(f"{package}: {run.stderr[-4000:]}")
    return json.loads(run.stdout.splitlines()[-1])


def main() -> None:
    wrong = []
    for seed, (theirs, ours) in enumerate(zip(results(UPSTREAM), results(HERE / "shim"), strict=True)):
        for key in sorted({*theirs, *ours}):
            if theirs.get(key) != ours.get(key):
                a, b = (json.dumps(x.get(key), ensure_ascii=False) for x in (theirs, ours))
                at = next((i for i, (p, q) in enumerate(zip(a, b)) if p != q), min(len(a), len(b)))
                wrong.append(f"case {seed} {key}:\n  upstream …{a[max(0, at - 80):at + 120]}\n  blood    …{b[max(0, at - 80):at + 120]}")
    if wrong:
        sys.exit(f"{len(wrong)} differences\n" + "\n".join(wrong[:8]))
    print(f"check_summarization: {CASES} conversations agree with upstream")


if __name__ == "__main__":
    emit() if sys.argv[1:] == ["emit"] else main()
