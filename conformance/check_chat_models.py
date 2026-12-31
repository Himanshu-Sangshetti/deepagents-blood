#!/usr/bin/env python3
"""Compare the Blood chat model layers with `ChatOpenAI` and `ChatAnthropic`, then attack them.

Both sides talk to the same local server, which records each request and serves a scripted reply. No model is called and
no network is used. The Blood side is the probe binary (`src/chat_probe.blood`).

    .venv/bin/python conformance/check_chat_models.py
"""

from __future__ import annotations

import base64
import json
import os
import random
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI

warnings.filterwarnings("ignore")

REPO = Path(__file__).resolve().parent.parent
KEY = "sk-local-secret-key"
failures: list[str] = []


def check(name: str, ok: bool, detail: Any = "") -> None:
    if not ok:
        failures.append(name)
        print(f"FAIL {name}: {str(detail)[:int(os.environ.get("CHECK_DETAIL", "700"))]}")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.replies: list[dict] = []
        self.requests: list[tuple[str, dict, Any]] = []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def script(self, *replies: dict) -> None:
        self.replies, self.requests = list(replies), []

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self.server.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        replies = self.server.replies
        self.answer(replies.pop(0) if len(replies) > 1 else replies[0])

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        headers = {k.lower(): v for k, v in self.headers.items()}
        self.server.requests.append((self.path, headers, json.loads(body)))
        replies = self.server.replies
        self.answer(replies.pop(0) if len(replies) > 1 else replies[0])

    def answer(self, reply: dict) -> None:
        if "raw" in reply:
            self.wfile.write(reply["raw"])
            return
        payload = reply.get("body", b"")
        if not isinstance(payload, bytes):
            payload = (payload if isinstance(payload, str) else json.dumps(payload)).encode()
        self.send_response(reply.get("status", 200))
        self.send_header("content-type", reply.get("type", "application/json"))
        for name, value in reply.get("headers", {}).items():
            self.send_header(name, value)
        if "pieces" not in reply:
            self.send_header("content-length", str(reply.get("length", len(payload))))
        self.end_headers()
        if "pieces" not in reply:
            self.wfile.write(payload)
            return
        for piece in reply["pieces"]:
            if isinstance(piece, float):
                time.sleep(piece)
            else:
                self.wfile.write(piece if isinstance(piece, bytes) else piece.encode())
                self.wfile.flush()


def sse(events: list[dict], done: bool = False) -> dict:
    text = "".join(
        (f"event: {e['type']}\n" if "type" in e else "") + f"data: {json.dumps(e)}\n\n" for e in events
    )
    return {"type": "text/event-stream", "body": text + ("data: [DONE]\n\n" if done else "")}


class Probe:
    def __init__(self, work: Path) -> None:
        built = os.environ.get("DEEPAGENTS_CHAT_PROBE")
        self.binary = Path(built) if built else work / "chat-probe"
        if not built:
            subprocess.run(["blood", "build", "deepagents.chat_probe.main", "-o", str(self.binary)], cwd=REPO, check=True,
                           stdout=subprocess.DEVNULL)
        self.cases = work / "cases.json"
        self.output = ""

    def run(self, case: dict, env: dict | None = None) -> Any:
        self.cases.write_text(json.dumps([case]))
        done = subprocess.run([str(self.binary), str(self.cases)], capture_output=True, text=True, timeout=60,
                              env={**os.environ, **(env or {})})
        self.output = done.stdout + done.stderr
        if done.returncode != 0 or not done.stdout:
            return {"crash": done.returncode, "stderr": done.stderr[-500:]}
        return json.loads(done.stdout.splitlines()[0])


def drop_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: drop_nulls(v) for k, v in value.items() if v is not None}
    return [drop_nulls(v) for v in value] if isinstance(value, list) else value


def normal(message: dict) -> dict:
    out = {
        "content": message["content"],
        "tool_calls": [{k: c[k] for k in ("name", "args", "id")} for c in message.get("tool_calls", [])],
        "invalid": [drop_nulls({k: c.get(k) for k in ("name", "args", "id", "error")})
                    for c in message.get("invalid_tool_calls", [])],
        "additional_kwargs": message.get("additional_kwargs", {}),
        "response_metadata": drop_nulls(message.get("response_metadata", {})),
    }
    if message.get("usage_metadata"):
        out["usage"] = message["usage_metadata"]
    return out


def upstream(model: Any, case: dict) -> Any:
    messages: list[BaseMessage] = ([case["system"]] if case.get("system") else []) + case["messages"]
    bound = model
    extra = dict(case.get("settings", {}))
    if case.get("tools") or "response_format" in case:
        if "tool_choice" in case:
            extra["tool_choice"] = case["tool_choice"]
        bound = model.bind_tools(case.get("tools", []), **extra)
    elif extra:
        bound = model.bind(**extra)
    try:
        if not case.get("stream"):
            return {"message": bound.invoke(messages).model_dump()}
        total = None
        for piece in bound.stream(messages):
            total = piece if total is None else total + piece
        return {"message": total.model_dump()}
    except Exception as error:  # noqa: BLE001
        return {"error": {"kind": type(error).__name__, "message": str(error),
                          "is": [c.__name__ for c in type(error).__mro__]}}


def request_of(case: dict) -> dict:
    return {
        "system": case["system"].model_dump() if case.get("system") else None,
        "messages": [m.model_dump() for m in case["messages"]],
        "tools": [{"name": t.get("function", t).get("name", t.get("type")), "definition": json.dumps(t),
                   "hosted": t.get("type", "function") != "function"} for t in case.get("tools", [])],
        "tool_choice": case.get("tool_choice"),
        "settings": case.get("settings"),
        "stream": case.get("stream", False),
        "response_format": case.get("response_format"),
    }


class Pair:
    """One provider, on both sides."""

    def __init__(self, provider: str, model: str, server: Server, probe: Probe, scheme: str = "http") -> None:
        self.provider, self.model, self.server, self.probe = provider, model, server, probe
        root = f"{scheme}://127.0.0.1:{server.server_port}"
        self.url = root + ("/v1" if provider == "openai" else "")

    def client(self, retries: int = 0, **settings: Any) -> Any:
        cls = ChatOpenAI if self.provider == "openai" else ChatAnthropic
        return cls(model=self.model, api_key=KEY, base_url=self.url, max_retries=retries, **settings)

    def blood_case(self, case: dict, **extra: Any) -> dict:
        return {"provider": self.provider, "model": self.model, "base_url": self.url, "api_key": KEY,
                "request": request_of(case), **extra}

    def compare(self, name: str, case: dict, *replies: dict, retries: int = 0, built: dict | None = None,
                **options: Any) -> None:
        name = f"{self.provider} {name}"
        self.server.script(*replies)
        built = built or {}
        options = {**built, **options}
        theirs = upstream(self.client(retries, **built), case)
        their_requests = self.server.requests
        self.server.script(*replies)
        ours = self.probe.run(self.blood_case(case, retries=retries, **options))
        our_requests = self.server.requests
        check(f"{name}: number of requests", len(our_requests) == len(their_requests),
              f"{len(our_requests)} != {len(their_requests)} {ours}")
        if our_requests and their_requests:
            (path, headers, body), (their_path, their_headers, their_body) = our_requests[0], their_requests[0]
            check(f"{name}: path", path == their_path, f"{path} != {their_path}")
            for header in ("authorization", "x-api-key", "anthropic-version", "anthropic-beta"):
                check(f"{name}: {header}", headers.get(header) == their_headers.get(header), headers.get(header))
            check(f"{name}: request", body == their_body,
                  f"\n  blood {json.dumps(body, sort_keys=True)}\n  upstream {json.dumps(their_body, sort_keys=True)}")
        if "message" in theirs and "message" in ours and self.provider == "openai":
            their_id = theirs["message"]["id"]
            their_id = None if their_id is None or their_id.startswith("lc_") else their_id
            check(f"{name}: message id", ours["message"]["id"] == their_id, f"{ours['message']['id']!r} != {their_id!r}")
        if "message" in theirs:
            got = normal(ours["message"]) if "message" in ours else ours
            check(f"{name}: message", got == normal(theirs["message"]),
                  f"\n  blood {json.dumps(got, sort_keys=True)}\n  upstream {json.dumps(normal(theirs['message']), sort_keys=True)}")
        elif "error" not in ours:
            check(f"{name}: error", False, f"upstream raised {theirs['error']}, blood answered {ours}")
        else:
            error, want = ours["error"], theirs["error"]
            check(f"{name}: error class", error["kind"] == want["kind"], f"{error['kind']} != {want['kind']}")
            check(f"{name}: error text", error["message"] == want["message"], f"{error['message']!r} != {want['message']!r}")
            classes = set((error["cause"] or {}).get("is", []))
            check(f"{name}: error bases", classes <= set(want["is"]), classes - set(want["is"]))
            for base in ("ContextOverflowError", "ModelRateLimitError", "APIStatusError", "APIConnectionError"):
                check(f"{name}: is_a {base}", (base in want["is"]) == (base in classes or base == error["kind"]), classes)


def tool(name: str, description: str = "Does a thing.") -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}


def conversations() -> dict[str, dict]:
    call = {"name": "ls", "args": {"path": "é \"q\"\n", "n": 1.5, "deep": [None, True]}, "id": "call_1"}
    png = "data:image/png;base64,AAAA"
    plain = {"system": SystemMessage("Be brief."), "messages": [HumanMessage("hi")]}
    loop = {
        "system": SystemMessage("sys"),
        "messages": [
            HumanMessage("list"), AIMessage("", tool_calls=[call, {"name": "ls", "args": {}, "id": "other.provider:2"}]),
            ToolMessage("out", tool_call_id="call_1", name="ls"),
            ToolMessage("no", tool_call_id="other.provider:2", status="error"),
            AIMessage("done  \n"), HumanMessage("more"), HumanMessage([{"type": "text", "text": "and more"}]),
            AIMessage(""), HumanMessage("last"), AIMessage("prefill  "),
        ],
        "tools": [tool("ls"), tool("cat", "")],
    }
    blocks = {
        "system": SystemMessage([{"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}},
                                 {"type": "text", "text": "b"}]),
        "messages": [
            HumanMessage([{"type": "text", "text": "see"}, {"type": "image_url", "image_url": {"url": png}},
                          {"type": "image", "base64": "BBBB", "mime_type": "image/jpeg"},
                          {"type": "image", "url": "https://example.com/a.png"},
                          {"type": "file", "base64": "CCCC", "mime_type": "application/pdf", "filename": "a.pdf"},
                          {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "DDDD"}}]),
            AIMessage([{"type": "thinking", "thinking": "hm", "signature": "s"}, {"type": "text", "text": "ok"},
                       {"type": "tool_use", "id": "call_1", "name": "ls", "input": {"path": "/"}},
                       {"type": "text", "text": "  "}],
                      tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "call_1"}]),
            ToolMessage([{"type": "text", "text": "r", "cache_control": {"type": "ephemeral"}, "id": "x"}],
                        tool_call_id="call_1"),
        ],
    }
    garbled = {
        "messages": [
            HumanMessage("x"),
            AIMessage("", invalid_tool_calls=[{"name": "ls", "args": "{bad", "id": "call_9", "error": "no"}]),
            ToolMessage("could not", tool_call_id="call_9", status="error"),
        ],
    }
    return {
        "plain": plain, "tool loop": loop, "content blocks": blocks, "garbled call": garbled,
        "forced tool": {**plain, "tools": [tool("ls")], "tool_choice": "ls"},
        "any tool": {**plain, "tools": [tool("ls")], "tool_choice": "any"},
        "settings": {**plain, "settings": {"max_tokens": 77}},
        "second system": {"system": SystemMessage("a"), "messages": [HumanMessage("x"), SystemMessage("b")]},
        "file url": {"messages": [HumanMessage([{"type": "file", "url": "https://x/a.pdf"}])]},
    }


B64 = base64.b64encode(bytes.fromhex("89504e470d0a1a0a0000000d49484452")).decode()
DATA = f"data:image/png;base64,{B64}"
TEXT = {"type": "text", "text": "look at é\n\"this\""}
# What a user may say besides one text.
CONTENTS = {
    "texts in a list": [TEXT, "and a bare text", ""],
    "no blocks": [],
    "an image by address": [TEXT, {"type": "image_url", "image_url": {"url": DATA, "detail": "low"}}, {"type": "image", "url": "https://example.com/x.png"}],
    "an image of version 0": [{"type": "image", "source_type": "base64", "data": B64, "mime_type": "image/png"}],
    "an image of version 1": [{"type": "image", "base64": B64, "mime_type": "image/png", "id": "b1"}],
    "an image as Anthropic has it": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": B64}}],
    "files": [
        {"type": "file", "base64": B64, "mime_type": "application/pdf", "filename": "a.pdf"},
        {"type": "file", "base64": B64, "mime_type": "application/zip"},
        {"type": "file", "file": {"file_data": f"data:application/pdf;base64,{B64}", "filename": "b.pdf"}},
        {"type": "text-plain", "text": "plain", "mime_type": "text/plain"},
    ],
    "sound": [TEXT, {"type": "audio", "base64": B64, "mime_type": "audio/wav"}],
    "blocks no model knows": [TEXT, {"type": "resource", "resource": {"uri": "file:///a.txt", "text": "body"}}, {"type": "non_standard", "value": {"type": "text", "text": "n"}}],
}


def openai_reply(message: dict, finish: str = "stop", **extra: Any) -> dict:
    return {"body": {"id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "served-model",
                     "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", **message}}],
                     **extra}}


def anthropic_reply(content: list, stop: str | None = "end_turn", **usage: Any) -> dict:
    return {"body": {"id": "msg_1", "type": "message", "role": "assistant", "model": "served-model", "content": content,
                     "stop_reason": stop, "stop_sequence": None,
                     "usage": {"input_tokens": 11, "output_tokens": 7, **usage}}}


def called(id: str, args: str, name: str = "ls") -> dict:
    return {"id": id, "type": "function", "function": {"name": name, "arguments": args}}


def chunk(delta: dict, finish: str | None = None, **extra: Any) -> dict:
    return {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "served-model",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra}


def openai_stream(*arguments: str, finish: str = "tool_calls") -> dict:
    events = [chunk({"role": "assistant", "content": ""}), chunk({"content": "he"}), chunk({"content": "y é"}),
              chunk({"tool_calls": [{"index": 0, **called("call_1", "")}]})]
    events += [chunk({"tool_calls": [{"index": 0, "function": {"arguments": a}}]}) for a in arguments]
    events += [chunk({"tool_calls": [{"index": 1, **called("call_2", "")}]}), chunk({}, finish, system_fingerprint="fp"),
               {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "served-model", "choices": [],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7,
                          "completion_tokens_details": {"reasoning_tokens": 2}}}]
    return sse(events, done=True)


def anthropic_events(blocks: list[tuple[dict, list[dict]]], stop: str = "tool_use") -> list[dict]:
    events: list[dict] = [{"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "served-model", "content": [], "stop_reason": None,
        "stop_sequence": None, "usage": {"input_tokens": 9, "output_tokens": 1, "cache_read_input_tokens": 4}}}]
    for index, (start, deltas) in enumerate(blocks):
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    return [*events, {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                      "usage": {"output_tokens": 12}}, {"type": "message_stop"}]


def anthropic_stream(*partial: str) -> dict:
    return sse(anthropic_events([
        ({"type": "thinking", "thinking": "", "signature": ""},
         [{"type": "thinking_delta", "thinking": "hm "}, {"type": "thinking_delta", "thinking": "ok"},
          {"type": "signature_delta", "signature": "sig"}]),
        ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "he"}, {"type": "text_delta", "text": "y"}]),
        ({"type": "tool_use", "id": "toolu_1", "name": "ls", "input": {}},
         [{"type": "input_json_delta", "partial_json": p} for p in partial]),
    ]))


ERRORS: list[tuple[str, int, Any]] = [
    ("context code", 400, {"error": {"message": "maximum context length is 1", "code": "context_length_exceeded"}}),
    ("context text", 400, {"type": "error", "error": {"type": "invalid_request_error", "message": "prompt is too long: 2 > 1"}}),
    ("bad request", 400, {"error": {"message": "it's \"bad\"", "n": 1.50, "list": [None, False]}}),
    ("unauthorised", 401, {"error": {"message": "bad key"}}), ("forbidden", 403, "no"), ("missing", 404, "nope"),
    ("conflict", 409, {}), ("too large", 413, "big"), ("unprocessable", 422, {"detail": "x"}),
    ("rate limit", 429, {"error": {"message": "slow down"}}), ("server", 500, ""), ("bad gateway", 502, "<html>é</html>"),
    ("overloaded", 529, {"type": "error"}), ("teapot", 418, "{}"),
]


def odd_messages() -> dict[str, Any]:
    """Messages no OpenAI server should send, by what is wrong with them."""
    good = called("c", "{}")
    calls = {
        "calls 5": 5, "calls true": True, "calls ''": "", "calls {}": {}, "calls an object": {"a": 1}, "calls text": "x",
        "call text": ["x"], "call 5": [5], "call list": [[1]], "call null": [good, None], "call empty": [{}],
        "function null": [{"id": "c", "function": None}], "function 5": [{"id": "c", "function": 5}],
        "function list": [{"id": "c", "function": [1]}], "function ''": [{"id": "c", "function": ""}],
        "function {}": [{"id": "c", "function": {}}], "name 5": [called("c", "{}", 5)], "name false": [called("c", "{}", False)],
        "id 5": [called(5, "{}")], "two bad": [called(5, "{}", 6), called(5, 7, 6)], "no name, bad json": [{"id": "c", "function": {"arguments": "{"}}],
        "bad id, bad json": [called(5, "{")],
    }
    calls |= {f"arguments {args!r}": [called("c", args)] for args in
              (7, 0, True, False, None, [], [1], {}, {"a": 1}, "7", "0", "[1]", "null", list(range(40)), ["é" * 40], ["aé" * 30])}
    out = {name: {"role": "assistant", "content": None, "tool_calls": value} for name, value in calls.items()}
    out |= {f"content {value!r}": {"role": "assistant", "content": value} for value in
            (5, True, False, {"a": 1}, {}, [], ["a", "b"], ["a", 5, {"b": 1}, None], [{"type": "text", "text": "a"}],
             [{"type": "text", "text": 5}], [{"text": "a"}, "b"], ["b", {"x": 1}, {"type": "text"}, {"text": None}])}
    for name, value in {"name": "bob", "name ''": "", "name 7": 7}.items():
        out[name] = {"role": "assistant", "content": "a", "name": value}
    for value in ({"name": "f", "arguments": "{}"}, {}, {"x": 1}, None, "x", 5, "", [["a", 1]], ["ab"], ["é1"], [], [["a"]], ["abc"], [5],
                  [["a", 1], ["a", 2]], [["a", 1], "xyz"], [[["l"], 1]], [{"k": 1, "v": 2}], [{}], [["name", None]]):
        out[f"function_call {value!r}"] = {"role": "assistant", "content": "a", "function_call": value}
    for value in (5, 5.5, 0, 10**25, True, False, "", "m", None, [1], {"a": 1}):
        out[f"id {value!r}"] = {"role": "assistant", "content": "a", "id": value}
    for value in ({"id": "au", "data": ""}, {"x": 1}, "zz", None):
        out[f"audio {value!r}"] = {"role": "assistant", "content": "a", "audio": value}
    return out | {"message text": "hi", "message 5": 5, "message null": None, "message list": []}


def differential(server: Server, probe: Probe) -> None:
    openai = Pair("openai", "gpt-4.1-mini", server, probe)
    anthropic = Pair("anthropic", "claude-sonnet-4-5", server, probe)
    text = {"type": "text", "text": "ok"}
    for name, case in conversations().items():
        openai.compare(name, case, openai_reply({"content": "ok"}))
        anthropic.compare(name, case, anthropic_reply([text]))
    codex = Pair("openai", "gpt-5.1-codex", server, probe)
    for name, content in CONTENTS.items():
        case = {"messages": [HumanMessage(content)]}
        openai.compare(f"said {name}", case, openai_reply({"content": "ok"}))
        anthropic.compare(f"said {name}", case, anthropic_reply([text]))
        codex.compare(f"said {name}", case, response([said("ok")]))
    for model in ("gpt-5", "o3-mini"):
        Pair("openai", model, server, probe).compare(model, conversations()["plain"], openai_reply({"content": "ok"}))
    Pair("anthropic", "claude-sonnet-4-6", server, probe).compare("profile max_tokens", conversations()["plain"],
                                                                  anthropic_reply([text]))

    ask = {"messages": [HumanMessage("go")], "tools": [tool("ls")]}
    usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
             "prompt_tokens_details": {"cached_tokens": 3, "audio_tokens": 0},
             "completion_tokens_details": {"reasoning_tokens": 1}}
    for finish in ("stop", "length", "content_filter", "weird"):
        openai.compare(f"finish {finish}", ask, openai_reply({"content": "part"}, finish, usage=usage))
    openai.compare("tool calls", ask, openai_reply(
        {"content": None, "tool_calls": [called("call_1", '{"path": "/"}'), called("call_2", "")]}, "tool_calls",
        usage=usage, system_fingerprint="fp", service_tier="flex"))
    for bad in ("{bad", '{"a": 1,}', '{"a" 1}', '{"a": "x', "[1,\n 2", '{"é": 1} x', "nul", '{"a": "\\q"}'):
        openai.compare(f"arguments {bad!r}", ask, openai_reply({"content": "", "tool_calls": [called("c", bad)]}, "tool_calls"))
    openai.compare("refusal", ask, openai_reply({"content": None, "refusal": "I will not."}))
    openai.compare("error in body", ask, {"body": {"error": {"message": "inside 200"}}})
    openai.compare("not json", ask, {"body": "<html>"})

    use = {"type": "tool_use", "id": "toolu_1", "name": "ls", "input": {"path": "/"}}
    anthropic.compare("tool use", ask, anthropic_reply([text, use], "tool_use", cache_read_input_tokens=5,
                                                       cache_creation_input_tokens=6))
    anthropic.compare("cache ages", ask, anthropic_reply([text], cache_creation_input_tokens=6, cache_creation={
        "ephemeral_5m_input_tokens": 6, "ephemeral_1h_input_tokens": 0}, output_tokens_details={"thinking_tokens": 2}))
    for stop in ("max_tokens", "stop_sequence", "refusal", "pause_turn", "new_reason"):
        anthropic.compare(f"stop {stop}", ask, anthropic_reply([text], stop))
    anthropic.compare("empty content", ask, anthropic_reply([]))
    anthropic.compare("thinking", ask, anthropic_reply([{"type": "thinking", "thinking": "t", "signature": "s"}, text]))

    streamed = {**ask, "stream": True}
    for name, pieces in {"whole": ('{"path":', ' "/é"}'), "cut off": ('{"path": "/a', ), "cut in key": ('{"pa', ),
                         "garbage": ("}{",), "a list": ("[1]",), "trailing comma": ('{"a": [1,',)}.items():
        openai.compare(f"stream {name}", streamed, openai_stream(*pieces))
        anthropic.compare(f"stream {name}", streamed, anthropic_stream(*pieces))
    plain_stream = {"messages": [HumanMessage("go")], "stream": True}
    openai.compare("stream text", plain_stream, sse([chunk({"content": "a"}), chunk({"content": "b"}, "stop")], done=True))
    anthropic.compare("stream text", plain_stream, sse(anthropic_events(
        [({"type": "text", "text": ""}, [{"type": "text_delta", "text": "a"}, {"type": "text_delta", "text": "b"}])], "end_turn")))
    for name, message in odd_messages().items():
        whole = openai_reply({})
        whole["body"]["choices"][0]["message"] = message
        openai.compare(f"odd {name}", ask, whole)
        delta = message
        if isinstance(message, dict) and isinstance(message.get("tool_calls"), list):
            delta = {**message, "tool_calls": [{"index": i, **c} if isinstance(c, dict) else c for i, c in enumerate(message["tool_calls"])]}
        openai.compare(f"odd stream {name}", plain_stream, sse([chunk(delta), chunk({}, "stop")], done=True))
    for value in (5, 0, 1.5, True, False, "x", "", {"a": 1}, {}, [], [5], [None], ["x"], [[1]], [{}]):
        whole = openai_reply({})
        whole["body"]["choices"] = value
        openai.compare(f"choices {value!r}", ask, whole)
        openai.compare(f"stream choices {value!r}", plain_stream, sse([{**chunk({}), "choices": value}], done=True))
    second = openai_reply({"content": "a"})
    second["body"]["choices"].append({"index": 1, "message": 5})
    openai.compare("a bad second choice", ask, second)
    openai.compare("stream ids of two pieces", plain_stream, sse([chunk({"id": "", "content": "a"}), chunk({"id": 5}), chunk({"id": "z"}, "stop")], done=True))
    a, b, c = ({"type": "text", "text": t} for t in "abc")
    piece = called("c", "{}")
    for name, deltas in {
        "text then blocks": [{"content": "a"}, {"content": [b]}, {"content": "c"}, {"content": "d"}, {"content": [c]}],
        "nothing then blocks": [{"content": ""}, {"content": [a]}],
        "no blocks then text": [{"content": []}, {"content": "a"}],
        "texts then text": [{"content": ["a", "b"]}, {"content": "c"}, {"content": [""]}],
        "indexed blocks": [{"content": [{**a, "index": 0}]}, {"content": [{**b, "index": 0}, {**c, "index": 1}]}, {"content": [{"index": 0, "n": 1, "o": {"p": "q"}, "l": [1]}]},
                           {"content": [{"index": 0, "n": 2, "o": {"p": "r", "s": None}, "l": [2]}]}],
        "blocks with ids": [{"content": [{**a, "index": 0, "id": "x"}]}, {"content": [{**b, "index": 0, "id": "y"}, {**c, "index": 0}]}],
        "blocks that clash": [{"content": [{**a, "index": 0}]}, {"content": [{"text": 5, "index": 0}]}],
        "blocks of other kinds": [{"content": [{**a, "index": 0}]}, {"content": [{"type": "non_standard", "value": {"type": "t", "v": "w"}, "index": 0}]}],
        "flags that differ": [{"content": [{"index": 0, "f": True}]}, {"content": [{"index": 0, "f": False}]}],
        "fractions that differ": [{"content": [{"index": 0, "f": 1.5}]}, {"content": [{"index": 0, "f": 2.5}]}],
        "function_call": [{"function_call": {"name": "f", "arguments": ""}}, {"function_call": {"arguments": '{"a"'}}, {"function_call": {"name": None, "arguments": ":1}"}}],
        "function_call that clashes": [{"function_call": {"name": "f", "arguments": "a"}}, {"function_call": {"arguments": 2}}],
        "calls without an index": [{"tool_calls": [piece]}, {"tool_calls": [piece]}],
        "one index, two ids": [{"tool_calls": [{**piece, "index": 0}]}, {"tool_calls": [{**piece, "id": "d", "index": 0}]}],
        "a refusal": [{"content": None, "refusal": "n"}, {"refusal": "o"}],
        "an index of text": [{"tool_calls": [{**piece, "index": "0"}]}],
        "an index of 1.0": [{"tool_calls": [{**piece, "index": 1.0}]}],
        "an index of 1.5": [{"tool_calls": [{**piece, "index": 1.5}]}],
        "an index of x": [{"tool_calls": [{**piece, "index": "x"}]}],
        "an index of a list": [{"tool_calls": [{**piece, "index": []}]}],
    }.items():
        openai.compare(f"stream {name}", plain_stream, sse([*map(chunk, deltas), chunk({}, "stop")], done=True))
    openai.compare("stream of nothing", plain_stream, sse([], done=True))
    openai.compare("stream error", plain_stream, sse([chunk({"content": "a"}), {"error": {"message": "boom", "type": "server_error"}}]))
    openai.compare("stream other error", plain_stream, sse([{"error": {"code": "x"}}]))
    anthropic.compare("stream error", plain_stream, sse([anthropic_events([])[0], {
        "type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}]))

    for name, status, body in ERRORS:
        for pair in (openai, anthropic):
            pair.compare(f"status {name}", ask, {"status": status, "body": body})
    for pair in (openai, anthropic):
        pair.compare("status in a stream call", plain_stream, {"status": 429, "body": {"error": {"message": "slow"}}})
        good = openai_reply({"content": "ok"}) if pair is openai else anthropic_reply([text])
        fast = {"retry-after-ms": "5"}
        for status in (408, 409, 429, 500, 529, 400, 404):
            pair.compare(f"retry {status}", ask, {"status": status, "body": "x", "headers": fast}, good, retries=2)
        pair.compare("retry gives up", ask, {"status": 503, "body": "x", "headers": fast}, retries=2)
        pair.compare("retry on the server's say", ask, {"status": 400, "body": "x", "headers": {**fast, "x-should-retry": "true"}},
                     good, retries=2)
        pair.compare("no retry on the server's say", ask, {"status": 500, "body": "x", "headers": {"x-should-retry": "false"}},
                     good, retries=2)
        pair.compare("no retry on a long wait", ask, {"status": 429, "body": "x", "headers": {"retry-after": "3600"}}, good,
                     retries=2)
        pair.compare("connection dropped", ask, {"raw": b""}, retries=1)
        pair.compare("a wait over two minutes", ask, {"status": 429, "body": "x", "headers": {"retry-after": "121"}}, good,
                     retries=1)

    # One event far over the 1 MiB line limit of Blood's own SSE parser.
    big = "x" * 1_500_000
    openai.compare("a 1.5 MB delta", plain_stream, sse([chunk({"content": big}, "stop")], done=True),
                   max_response_bytes=8_000_000)
    openai.compare("1.5 MB of arguments", streamed, openai_stream(json.dumps({"path": big})), max_response_bytes=8_000_000)
    anthropic.compare("a 1.5 MB delta", plain_stream, sse(anthropic_events(
        [({"type": "text", "text": ""}, [{"type": "text_delta", "text": big}])], "end_turn")), max_response_bytes=8_000_000)
    anthropic.compare("1.5 MB of arguments", streamed, anthropic_stream(json.dumps({"path": big})),
                      max_response_bytes=8_000_000)


def fidelity(server: Server, probe: Probe) -> None:
    """Cases where a reply or request was once altered, dropped or turned into something else."""
    openai = Pair("openai", "gpt-4.1-mini", server, probe)
    anthropic = Pair("anthropic", "claude-sonnet-4-5", server, probe)
    ask = {"messages": [HumanMessage("go")], "tools": [tool("ls")]}
    plain_stream = {"messages": [HumanMessage("go")], "stream": True}
    hi = {"messages": [HumanMessage("x")]}
    done = openai_reply({"content": "ok"})
    said = anthropic_reply([{"type": "text", "text": "ok"}])
    end = chunk({}, "stop")

    for model in ("oé-mini", "o", "é", "o1-mini", "o1é", "ø1", "gpt-é", "o3é"):
        system = {"system": SystemMessage("s"), **hi}
        Pair("openai", model, server, probe).compare(f"model {model}", system, done)

    piece = {"index": 0, **called("c", "{}")}
    for name, deltas in {"a call then stop": [{"tool_calls": [piece]}], "a refusal then stop": [{"refusal": "no"}]}.items():
        openai.compare(f"stream {name}", plain_stream, sse([*map(chunk, deltas), end], done=True))

    def pieces(name: str, *calls: list[dict]) -> None:
        openai.compare(f"stream {name}", plain_stream, sse([chunk({"tool_calls": c}) for c in calls] + [end], done=True))

    def part(index: int | None, id: str | None, name: str | None = None, arguments: Any = None) -> list[dict]:
        out: dict = {"id": id, "function": {"name": name, "arguments": arguments}}
        return [out if index is None else {"index": index, **out}]

    pieces("one index, two ids", part(0, "a", "f", "{}"), part(0, "b", "g", "{}"))
    pieces("an empty id", part(0, "a", "f", '{"x"'), part(0, "", None, ":1}"))
    pieces("a late id", part(0, None, "f", '{"x"'), part(0, "a", None, ":1}"))
    pieces("no index", part(None, "a", "f", "{}"), part(None, "b", "g", "{}"))
    for label, function in {"missing": {}, "null": {"function": None}, "a number": {"function": 2}}.items():
        pieces(f"function {label}", [{"index": 0, "id": "c", **function}, piece])
    for arguments in (5, {"a": 1}, {}, True):
        pieces(f"arguments {arguments!r}", part(0, "c", "ls", arguments))

    def calls(name: str, *raw: Any) -> None:
        openai.compare(name, ask, openai_reply({"content": None, "tool_calls": list(raw)}, "tool_calls"))

    long = json.dumps("é" * 60)
    for arguments in ("1", "[1]", '"s"', "true", "1.5", "0", "[]", "null", long, json.dumps("a" + "é" * 60), 5, {"a": 1}, {}):
        calls(f"arguments {str(arguments)[:20]!r}", called("c", arguments))
    calls("several wrong arguments", called("a", 5), called("b", "1"), called("d", "{}"), called("e", "[2]"))
    for label, raw in {"no function": {"id": "c"}, "null function": {"id": "c", "function": None},
                       "number function": {"id": "c", "function": 2}, "string function": {"id": "c", "function": "f"},
                       "list function": {"id": "c", "function": [1]}}.items():
        calls(label, raw)

    png = {"type": "image", "base64": "AAAA", "mime_type": "image/png"}
    blocks: dict[str, dict] = {
        "detail": {**png, "extras": {"detail": "high"}},
        "breakpoint in extras": {**png, "extras": {"prompt_cache_breakpoint": {"mode": "explicit"}}},
        "breakpoint": {**png, "prompt_cache_breakpoint": {"mode": "explicit"}},
        "url with detail": {"type": "image", "url": "https://x/a.png", "extras": {"detail": "low"}},
        "no mime type": {"type": "image", "base64": "AAAA"},
        "source_type with base64": {"type": "image", "source_type": "base64", "base64": "AAAA", "mime_type": "image/png"},
        "source_type with data": {"type": "image", "source_type": "base64", "data": "AAAA", "mime_type": "image/png"},
        "empty base64 and data": {"type": "image", "base64": "", "data": "DDDD", "mime_type": "image/png"},
        "file without data": {"type": "file", "source_type": "base64", "base64": "AAAA", "mime_type": "application/pdf"},
        "plain text, empty mime": {"type": "text-plain", "text": "t", "mime_type": ""},
    }
    for name, block in blocks.items():
        case = {"messages": [HumanMessage([block])]}
        if name != "plain text, empty mime":
            openai.compare(f"block {name}", case, done)
        anthropic.compare(f"block {name}", case, said)

    wrapped = {"type": "non_standard", "value": {"type": "text", "text": "wrapped"}}
    change = {"type": "tool_addition", "tool": {"type": "tool_reference", "name": "ls"}}
    anthropic.compare("wrapped system text", {"system": SystemMessage([wrapped]), **hi}, said)
    anthropic.compare("hoisted tool change", {"messages": [HumanMessage("x"), SystemMessage(
        [{"type": "text", "text": "s"}, change])]}, said)
    anthropic.compare("leading tool change", {"system": SystemMessage([change]), **hi}, said)

    text_events = sse(anthropic_events(
        [({"type": "text", "text": ""}, [{"type": "text_delta", "text": "h"}, {"type": "text_delta", "text": "i"}])], "end_turn"))
    for label, citations in {"uncited": {}, "cited": {"citations": {"enabled": True}}}.items():
        document = {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "d"}, **citations}
        anthropic.compare(f"stream with an {label} document", {"messages": [HumanMessage([document])], "stream": True},
                          text_events)
    for model in ("claude-fable-5", "claude-mythos-5-2", "claude-opus-5-6", "claude-sonnet-5-6", "claude-sonnet-5"):
        pair = Pair("anthropic", model, server, probe)
        pair.compare(f"stream {model}", plain_stream, text_events)
        pair.compare(f"sampling settings {model}", {**hi, "settings": {"temperature": 0.5}}, said)
    for label, settings in {
        "thinking": {"thinking": {"type": "adaptive"}},
        "mcp servers": {"mcp_servers": [{"type": "url", "url": "https://x/mcp", "name": "x"}]},
        "compaction": {"betas": ["compact-2026-01-12"],
                       "context_management": {"edits": [{"type": "compact_20260112"}]}},
    }.items():
        anthropic.compare(f"stream with {label}", {**plain_stream, "settings": settings}, text_events)

    opus = Pair("anthropic", "claude-opus-5", server, probe)
    fable = Pair("anthropic", "claude-fable-5", server, probe)
    disabled = {"thinking": {"type": "disabled"}}
    for label, settings in {
        "top_k": {"top_k": 3}, "top_p": {"top_p": 0.5}, "temperature one": {"temperature": 1},
        "thinking off": disabled, "a thinking budget": {"thinking": {"type": "enabled", "budget_tokens": 2000}},
        "thinking off at xhigh": {**disabled, "output_config": {"effort": "xhigh"}},
    }.items():
        fable.compare(f"fable {label}", {**hi, "settings": settings}, said)
        opus.compare(f"opus {label}", {**hi, "settings": settings}, said)

    for kind, name in (("web_fetch_20250910", "web_fetch"), ("code_execution_20250522", "code_execution"),
                       ("memory_20250818", "memory"), ("bash_20250124", "bash")):
        anthropic.compare(f"beta for {name}", {**hi, "tools": [{"type": kind, "name": name}]}, said)
    for label, settings in {"a task budget": {"output_config": {"task_budget": {"type": "tokens", "total": 20000}}},
                            "thinking updates": {"thinking": {"type": "adaptive", "display": "updates"}}}.items():
        anthropic.compare(f"beta for {label}", {**hi, "settings": settings}, said)
    anthropic.compare("file without a mime type", {"messages": [HumanMessage([{"type": "file", "base64": "AAAA"}])]}, said)
    for source_type in ("url", "base64", "id", "text"):
        for kind in ("image", "file"):
            case = {"messages": [HumanMessage([{"type": kind, "source_type": source_type}])]}
            openai.compare(f"empty legacy {kind} {source_type}", case, done)
            anthropic.compare(f"empty legacy {kind} {source_type}", case, said)

    kinds = ("char_location", "page_location", "content_block_location", "search_result_location", "web_search_result_location")
    cites = [{"type": kind, "cited_text": "q"} for kind in kinds]
    anthropic.compare("citations", ask, anthropic_reply([{"type": "text", "text": "hi", "citations": cites}]))
    for cite in cites:
        anthropic.compare(f"streamed {cite['type']}", {**ask, "stream": True}, sse(anthropic_events([(
            {"type": "text", "text": ""}, [{"type": "citations_delta", "citation": cite}, {"type": "text_delta", "text": "hi"}])],
            "end_turn")))

    reply = anthropic_reply([{"type": "text", "text": "ok"}])
    del reply["body"]["usage"]
    anthropic.compare("no usage", ask, reply)
    events = anthropic_events([({"type": "text", "text": ""}, [{"type": "text_delta", "text": "a"}])], "end_turn")
    del events[-2]["usage"], events[0]["message"]["usage"]
    anthropic.compare("no usage in a stream", {**ask, "stream": True}, sse(events))

    for kind in ("advisor_tool_result", "web_search_tool_result", "web_fetch_tool_result", "tool_use", "server_tool_use"):
        block = {"type": kind, "tool_use_id": "s", "id": "s", "name": "n", "input": {}, "content": [],
                 "caller": {"type": "direct"}}
        anthropic.compare(f"direct caller on a streamed {kind}", {**ask, "stream": True},
                          sse(anthropic_events([(block, [])], "end_turn")))
    for value in ("s", [1], 1, None):
        anthropic.compare(f"tool input {value!r}", ask, anthropic_reply(
            [{"type": "tool_use", "id": "t", "name": "ls", "input": value}], "tool_use"))
    anthropic.compare("no tool input", ask, anthropic_reply([{"type": "tool_use", "id": "t", "name": "ls"}], "tool_use"))


def hostile(server: Server, probe: Probe) -> None:
    for pair in (Pair("openai", "m", server, probe), Pair("anthropic", "m", server, probe)):
        name = pair.provider
        ask = {"messages": [HumanMessage("go")]}
        streamed = {**ask, "stream": True}

        def kind(case: dict, reply: dict, **extra: Any) -> str:
            server.script(reply)
            out = probe.run(pair.blood_case(case, **extra))
            check(f"{name}: no key in output", KEY not in probe.output, probe.output[:200])
            check(f"{name}: no crash", "crash" not in out, out)
            return out.get("error", {}).get("kind", "message" if "message" in out else "crash")

        def expect(label: str, got: str, *want: str) -> None:
            check(f"{name}: {label}", got in want, got)

        prefix = "OpenAI" if name == "openai" else "Anthropic"
        expect("echoed key", kind(ask, {"status": 401, "body": {"error": {"message": f"bad key {KEY}"}}}),
               f"{prefix}AuthenticationError")
        expect("silent server", kind(ask, {"pieces": [1.5]}, headers_timeout_ms=200, idle_timeout_ms=200),
               f"{prefix}TimeoutError")
        first = "data: {}\n\n"
        expect("stalled stream", kind(streamed, {"type": "text/event-stream", "pieces": [first, 1.5]}, idle_timeout_ms=200),
               f"{prefix}TimeoutError")
        expect("endless drip", kind(streamed, {"type": "text/event-stream", "pieces": [": x\n\n", 0.1] * 30},
                                    total_timeout_ms=500), f"{prefix}TimeoutError")
        expect("huge reply", kind(ask, {"body": b"x" * 2000}, max_response_bytes=1000), "ValueError")
        expect("huge stream", kind(streamed, {"type": "text/event-stream", "pieces": [": " + "x" * 600 + "\n\n"] * 5},
                                   max_response_bytes=1000), "ValueError")
        expect("short body", kind(ask, {"body": b"{}", "length": 100}), f"{prefix}ConnectionError")
        expect("not http", kind(ask, {"raw": b"SSH-2.0\r\n"}), f"{prefix}ConnectionError")
        expect("redirect to a closed port", kind(ask, {"status": 302, "headers": {"location": "http://127.0.0.1:1/"}}), f"{prefix}ConnectionError")
        for label, body in {"deep": "[" * 5000, "wrong shapes": '{"choices": 1, "content": 1, "usage": []}',
                            "null": "null", "list": "[]", "nothing": "", "bytes": b"\xff\xfe{",
                            "odd fields": '{"choices": [{"message": {"tool_calls": [1, {"function": 2}]}}], "content": [1, "a", {}]}',
                            "huge numbers": '{"choices": [], "content": [], "usage": {"input_tokens": 1e999}}'}.items():
            kind(ask, {"body": body})
        for label, body in {"noise": b"\xff\x00data: \n\n:::\n", "bad json": "data: {\n\n", "shapes": "data: []\n\ndata: 1\n\n",
                            "cut": "data: {\"type\": \"content_block_delta\"", "huge index": 'data: {"choices": [{"delta": {"tool_calls": [{"index": 999999999999, "function": {}}]}}]}\n\n'}.items():
            kind(streamed, {"type": "text/event-stream", "body": body})

        most = 2**63 - 1
        usage = {"prompt_tokens": most, "completion_tokens": most, "total_tokens": 1, "input_tokens": most,
                 "output_tokens": most, "cache_read_input_tokens": most, "cache_creation_input_tokens": most,
                 "prompt_tokens_details": {"cached_tokens": -most}, "completion_tokens_details": {"reasoning_tokens": -most}}
        expect("huge token counts", kind(ask, {"body": {"choices": [{"message": {"role": "assistant"}}], "content": [], "usage": usage,
                                                        "service_tier": "flex"}}), "message")
        stream_usage = sse([{"choices": [], "usage": usage}], done=True) if name == "openai" else sse(
            [anthropic_events([])[0], {"type": "message_delta", "delta": {}, "usage": usage}])
        expect("huge token counts in a stream", kind(streamed, stream_usage), "message")
        for date in ("Fri, 31 Dec 9999 23:59:59 GMT", "Fri, 31 Dec 99999999999999999999 23:59:59 GMT"):
            expect(f"retry-after {date}", kind(ask, {"status": 429, "headers": {"retry-after": date}}), f"{prefix}RateLimitError")

        echo = f"Incorrect API key provided: {KEY}"
        for label, body in {"error text": {"error": echo}, "error object": {"error": {"message": echo}},
                            "a bare string": json.dumps(echo), "a list": [echo], "key names": {KEY: 1},
                            "a long string": json.dumps("x" * 190 + KEY), "no choices": {"choices": None, KEY: KEY}}.items():
            kind(ask, {"body": body})
            check(f"{name}: no part of the key from {label}", KEY[:8] not in probe.output, probe.output[:300])

        good = openai_stream('{}', finish="stop") if name == "openai" else anthropic_stream("{}")
        server.script(good)
        out = probe.run(pair.blood_case(streamed, stop_after=1))
        check(f"{name}: a caller can stop a stream", len(out.get("chunks", [])) == 1, out)
        server.script({"status": 500, "body": "x", "headers": {"retry-after-ms": "1"}}, good)
        out = probe.run(pair.blood_case(streamed, retries=1))
        check(f"{name}: a refused stream is retried", "message" in out and len(server.requests) == 2, out)
        server.script({"type": "text/event-stream", "pieces": [good["body"][:good["body"].find("\n\n") + 2], 1.5]}, good)
        out = probe.run(pair.blood_case(streamed, retries=2, idle_timeout_ms=200))
        check(f"{name}: a started stream is not retried", "error" in out and len(server.requests) == 1, out)


def response(output: list, **extra: Any) -> dict:
    return {"body": {"id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": "served-model",
                     "output": output, "error": None, "incomplete_details": None, "metadata": {}, "user": None,
                     "usage": {"input_tokens": 10, "output_tokens": 6, "total_tokens": 16,
                               "input_tokens_details": {"cached_tokens": 3},
                               "output_tokens_details": {"reasoning_tokens": 2}}, **extra}}


def said(text: str, id: str = "msg_1", **extra: Any) -> dict:
    return {"type": "message", "id": id, "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}], **extra}


def asked(arguments: str, call: str = "call_1", id: str = "fc_1", name: str = "ls") -> dict:
    return {"type": "function_call", "id": id, "call_id": call, "name": name, "arguments": arguments, "status": "completed"}


def reasoned(**extra: Any) -> dict:
    return {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "thought it over"}], **extra}


def response_stream(output: list[dict], status: str = "completed", pieces: int = 2, done: bool = True, **extra: Any) -> dict:
    """The events a server sends for `output`, then the finished response."""
    whole = response(output, status=status, **extra)["body"]
    events: list[dict] = [{"type": "response.created", "response": {**whole, "status": "in_progress", "output": [], "usage": None}}]

    def split(text: str) -> list[str]:
        size = max(1, len(text) // pieces)
        return [text[i:i + size] for i in range(0, len(text), size)]

    for at, item in enumerate(output):
        kind = item["type"]
        head = {"output_index": at}
        inside = {**head, "item_id": item.get("id")}
        start = dict(item)
        if kind == "function_call":
            start["arguments"] = ""
        if kind == "custom_tool_call":
            start["input"] = ""
        if kind == "message":
            start["content"] = []
        if kind == "reasoning":
            start["summary"] = []
        events.append({"type": "response.output_item.added", **head, "item": start})
        if kind == "message":
            for part, content in enumerate(item["content"]):
                if content["type"] == "refusal":
                    events.append({"type": "response.refusal.done", **inside, "content_index": part, "refusal": content["refusal"]})
                    continue
                events += [{"type": "response.output_text.delta", **inside, "content_index": part, "delta": d, "logprobs": []}
                           for d in split(content["text"])]
                events += [{"type": "response.output_text.annotation.added", **inside, "content_index": part,
                            "annotation_index": n, "annotation": note} for n, note in enumerate(content["annotations"])]
                events.append({"type": "response.output_text.done", **inside, "content_index": part, "text": content["text"],
                               "logprobs": []})
        if kind == "function_call":
            sent = split(item["arguments"])
            events += [{"type": "response.function_call_arguments.delta", **inside, "delta": d}
                       for d in (sent if done else sent[:-1])]
            if done:
                events.append({"type": "response.function_call_arguments.done", **inside, "arguments": item["arguments"]})
        if kind == "reasoning":
            for part, summary in enumerate(item["summary"]):
                events.append({"type": "response.reasoning_summary_part.added", **inside, "summary_index": part,
                               "part": {"type": "summary_text", "text": ""}})
                events += [{"type": "response.reasoning_summary_text.delta", **inside, "summary_index": part, "delta": d}
                           for d in split(summary["text"])]
        if done:
            events.append({"type": "response.output_item.done", **head, "item": item})
    events.append({"type": "response.completed" if status == "completed" else "response.incomplete", "response": whole})
    return sse([{**e, "sequence_number": n} for n, e in enumerate(events)])


def responses(server: Server, probe: Probe) -> None:
    openai = Pair("openai", "gpt-4.1-mini", server, probe)
    forced = {"use_responses_api": True}
    text = response([said("ok")])
    for name, case in conversations().items():
        openai.compare(f"responses {name}", case, text, built=forced)
    ask = {"messages": [HumanMessage("go")], "tools": [tool("ls")]}
    call = {"name": "ls", "args": {"path": "é \"q\""}, "id": "call_1"}
    for model in ("gpt-5-codex", "gpt-5.4-pro", "gpt-6", "gpt-6-luna", "gpt-5", "o3-mini"):
        pair = Pair("openai", model, server, probe)
        reply = text if "codex" in model or "pro" in model or model.startswith("gpt-6") else openai_reply({"content": "ok"})
        pair.compare(f"route {model} with tools", ask, reply)
        plain = openai_reply({"content": "ok"}) if not ("codex" in model or "pro" in model) else text
        pair.compare(f"route {model} without tools", {"messages": [HumanMessage("x")]}, plain)
    Pair("openai", "gpt-5-codex", server, probe).compare("responses turned off", ask, openai_reply({"content": "ok"}),
                                                        built={"use_responses_api": False})
    for name, settings in {"reasoning": {"reasoning": {"effort": "low", "summary": "auto"}}, "include": {"include": ["x"]},
                           "truncation": {"truncation": "auto"}, "previous id": {"previous_response_id": "resp_0"},
                           "text": {"text": {"verbosity": "low"}}}.items():
        openai.compare(f"route by {name}", {**ask, "settings": settings}, text)
    openai.compare("route by a built-in tool", {"messages": [HumanMessage("x")], "tools": [{"type": "web_search"}]}, text)
    openai.compare("responses settings", {**ask, "settings": {"reasoning_effort": "high", "max_tokens": 9, "verbosity": "low",
                                                             "parallel_tool_calls": False, "store": False}}, text, built=forced)
    for choice in ("ls", "any", "auto", "none"):
        openai.compare(f"responses tool choice {choice}", {**ask, "tool_choice": choice}, text, built=forced)

    history = [
        HumanMessage("list"),
        AIMessage(content=[reasoned(), said("x")["content"][0] | {"type": "text", "id": "msg_a", "index": 0},
                           {"type": "text", "text": "y", "id": "msg_a"}, {"type": "text", "text": "z", "id": "lc_auto"},
                           asked('{"path": "é"}'), {"type": "refusal", "refusal": "no", "id": "msg_b"},
                           {"type": "web_search_call", "id": "ws_1", "status": "completed"},
                           {"type": "image_generation_call", "id": "ig_1", "result": "AAAA"},
                           {"type": "tool_use", "id": "t", "name": "n", "input": {}}],
                  tool_calls=[call, {"name": "cat", "args": {}, "id": "call_2"}],
                  response_metadata={"model_provider": "openai"}, id="resp_0"),
        ToolMessage("out", tool_call_id="call_1", name="ls"),
        ToolMessage([{"type": "text", "text": "r", "id": "x"}, {"type": "image", "base64": "AAAA", "mime_type": "image/png"}],
                    tool_call_id="call_2"),
        AIMessage("plain answer"),
        HumanMessage([{"type": "text", "text": "see"}, {"type": "image_url", "image_url": {"url": "data:x", "detail": "low"}},
                      {"type": "file", "url": "https://example.com/a.pdf"}, {"type": "file", "file_id": "file_1"},
                      {"type": "file", "base64": "CCCC", "mime_type": "application/pdf", "filename": "a.pdf"},
                      {"type": "input_text", "text": "raw"}, {"type": "mystery"}]),
        SystemMessage("later"),
    ]
    for store in (None, False):
        settings = {} if store is None else {"store": store}
        openai.compare(f"responses history store={store}", {"system": SystemMessage("s"), "messages": history, "tools": [tool("ls")],
                                                            "settings": settings}, text, built=forced)
    openai.compare("responses tool objects", {"messages": [HumanMessage("x"), AIMessage("", tool_calls=[call]),
                                                          ToolMessage([{"a": 1, "é": None}], tool_call_id="call_1")]},
                   text, built=forced)

    cited = said("ok")
    cited["content"][0]["annotations"] = [
        {"type": "url_citation", "url": "https://x", "title": "t", "start_index": 0, "end_index": 2},
        {"type": "file_citation", "file_id": "f", "filename": "a", "index": 4}]
    outputs = {
        "text": [said("he said é")], "two messages": [said("a"), said("b", "msg_2", phase="final_answer")],
        "call": [asked('{"path": "/é"}')], "reasoning and calls": [reasoned(), said("x"), asked("{}"), asked("{}", "call_2", "fc_2")],
        "encrypted": [reasoned(encrypted_content="secret"), said("x")], "cited": [cited],
        "refusal": [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                     "content": [{"type": "refusal", "refusal": "I will not."}]}],
        "search": [{"type": "web_search_call", "id": "ws_1", "status": "completed", "action": {"type": "search", "query": "q"}},
                   said("found")],
        "nothing": [],
    }
    for name, output in outputs.items():
        openai.compare(f"responses reply {name}", ask, response(output), built=forced)
        openai.compare(f"responses stream {name}", {**ask, "stream": True}, response_stream(output), built=forced)
    for bad in ("{bad", '{"a" 1}', '{"a": "\n"}', ""):
        openai.compare(f"responses arguments {bad!r}", ask, response([asked(bad)]), built=forced)
        openai.compare(f"responses stream arguments {bad!r}", {**ask, "stream": True}, response_stream([asked(bad)]), built=forced)
    openai.compare("responses stream without done events", {**ask, "stream": True},
                   response_stream([asked('{"path": "/a/b/c"}')], done=False), built=forced)
    for reason in ("max_output_tokens", "content_filter", "other"):
        extra = {"incomplete_details": {"reason": reason}}
        openai.compare(f"responses incomplete {reason}", ask, response([said("part")], status="incomplete", **extra), built=forced)
        openai.compare(f"responses stream incomplete {reason}", {**ask, "stream": True},
                       response_stream([said("part")], status="incomplete", **extra), built=forced)
    openai.compare("responses priority tier", ask, response([said("ok")], service_tier="priority"), built=forced)
    failed = {"code": "server_error", "message": "it broke"}
    openai.compare("responses error", ask, response([], status="failed", error=failed), built=forced)
    for code in ("server_error", "invalid_prompt"):
        openai.compare(f"responses stream failed {code}", {**ask, "stream": True}, sse([
            {"type": "response.failed", "sequence_number": 0,
             "response": response([], status="failed", error={"code": code, "message": "it broke"})["body"]}]), built=forced)
        openai.compare(f"responses stream error {code}", {**ask, "stream": True},
                       sse([{"type": "error", "sequence_number": 0, "code": code, "message": "bad", "param": None}]), built=forced)
    openai.compare("responses no events", {**ask, "stream": True}, sse([]), built=forced)
    for name, status, body in ERRORS:
        openai.compare(f"responses {name}", ask, {"status": status, "body": body}, built=forced)

    schema = {"title": "Answer", "description": "The answer.", "type": "object",
              "properties": {"text": {"type": "string", "format": "weird", "minLength": 1},
                             "tags": {"type": "array", "items": {"type": "string", "format": "uuid"}, "minItems": 3},
                             "who": {"anyOf": [{"$ref": "#/$defs/Who"}, {"type": "null"}], "default": None},
                             "n": {"oneOf": [{"type": "integer", "minimum": 1}, {"type": "number", "enum": [1, 2]}]}},
              "required": ["text"], "$defs": {"Who": {"type": "object", "title": "Who", "properties": {"name": {"type": "string"}}}}}
    anthropic = Pair("anthropic", "claude-sonnet-4-5", server, probe)
    provider = {"kind": "provider", "schemas": []}
    for strict in (False, True):
        inner = {"name": "Answer", "schema": schema, **({"strict": True} if strict else {})}
        rf = {"type": "json_schema", "json_schema": inner}
        for tools in ([], [tool("ls")["function"]]):
            name = f"format strict={strict} tools={len(tools)}"
            common = {"messages": [HumanMessage("go")], "tools": tools, "response_format": provider}
            chat = {**common, "settings": {"response_format": rf, "strict": True}}
            openai.compare(name, chat, openai_reply({"content": '{"text": "a"}'}))
            openai.compare(f"stream {name}", {**chat, "stream": True},
                           sse([chunk({"role": "assistant", "content": '{"text": '}), chunk({"content": '"a"}'}, "stop")], done=True))
            anthropic.compare(name, {**common, "settings": {"response_format": rf}},
                              anthropic_reply([{"type": "text", "text": '{"text": "a"}'}]))
            echoed = response([said('{"text": "a"}')], text={"format": {"type": "json_schema", "name": "Answer", "schema": {}}})
            openai.compare(f"responses {name}", {**common, "settings": {"response_format": rf}}, echoed, built=forced)
    chat_format = {"messages": [HumanMessage("go")], "tools": [], "response_format": provider,
                   "settings": {"response_format": {"type": "json_schema", "json_schema": {"name": "Answer", "schema": schema}},
                                "strict": True}}
    for finish in ("length", "content_filter"):
        openai.compare(f"format finish {finish}", chat_format, openai_reply({"content": "{"}, finish))
    openai.compare("json mode", {"messages": [HumanMessage("go")], "settings": {"response_format": {"type": "json_object"}}},
                   response([said("{}")]), built=forced)

    hosted = {"file_search": {"vector_store_ids": ["v"]}, "web_search_preview": {}, "web_search": {},
              "computer_use_preview": {"display_width": 1, "display_height": 1, "environment": "browser"},
              "code_interpreter": {"container": {"type": "auto"}}, "mcp": {"server_label": "s", "server_url": "https://x"},
              "image_generation": {}, "tool_search": {}, "apply_patch": {}}
    codex = Pair("openai", "gpt-5-codex", server, probe)
    for kind, fields in hosted.items():
        forced_case = {"messages": [HumanMessage("x")], "tools": [{"type": kind, **fields}, tool("ls")], "tool_choice": kind}
        codex.compare(f"forced hosted tool {kind}", forced_case, text)
        openai.compare(f"forced hosted tool {kind} on chat", forced_case, openai_reply({"content": "ok"}),
                       built={"use_responses_api": False})
    codex.compare("forced function beside a hosted tool",
                  {"messages": [HumanMessage("x")], "tools": [{"type": "web_search"}, tool("ls")], "tool_choice": "ls"}, text)

    stop = {"messages": [HumanMessage("x")]}
    for pair, reply in ((openai, openai_reply({"content": "ok"})), (anthropic, anthropic_reply([{"type": "text", "text": "ok"}]))):
        key = "stop" if pair.provider == "openai" else "stop_sequences"
        pair.compare("stop argument", {**stop, "settings": {"stop": ["END", "é"]}}, reply)
        pair.compare("stop built in", stop, reply, built={key: ["END"]} if pair.provider == "openai" else {"stop_sequences": ["END"]},
                     stop=["END"])
    openai.compare("responses has no stop", {**stop, "settings": {"stop": ["END"]}}, text, built={**forced, "stop": ["X"]})


def redirect_forms(server: Server, probe: Probe) -> None:
    """Each `Location` is followed, or not, to the same request httpx makes."""
    port = server.server_port
    forms = ["moved", "", "?a=1", "#part", "/a b", "/a\\b", "/a`b", "/[x]", "/é".encode().decode("latin-1"), "/%zz", "/a/../b",
             "  /padded  ", "../up", f"//127.0.0.1:{port}/schemeless", f"http://127.0.0.1:{port}/a b?c d",
             f"http://localhost:{port}/elsewhere", "http:///hostless", "ftp://127.0.0.1/x", "http://[::1"]
    for provider in ("openai", "anthropic"):
        pair = Pair(provider, "m", server, probe)
        reply = openai_reply({"content": "ok"}) if provider == "openai" else anthropic_reply([{"type": "text", "text": "ok"}])
        case = {"messages": [HumanMessage("x")]}
        for location in forms:
            name = f"{provider} location {location!r}"
            script = ({"status": 307, "headers": {"location": location}}, reply)

            def seen() -> list:
                # httpx sends `[`, `]`, `\\` and a lone `%` as they are; Blood's client only takes them encoded.
                return [(unquote(path), body is None, {h: headers.get(h) for h in ("authorization", "x-api-key", "content-type")})
                        for path, headers, body in server.requests]

            server.script(*script)
            theirs = upstream(pair.client(), case)
            want = seen()
            server.script(*script)
            ours = probe.run(pair.blood_case(case))
            got = seen()
            check(f"{name}: requests", got == want, f"\n  blood {got}\n  upstream {want}")
            check(f"{name}: outcome", ("message" in ours) == ("message" in theirs), (ours, theirs))
            if "error" in ours and "error" in theirs:
                check(f"{name}: error", ours["error"]["message"] == theirs["error"]["message"], (ours, theirs))


def hostile_responses(server: Server, probe: Probe) -> None:
    """Replies no Responses server should send, and random damage to good ones: an answer or an error, never a crash."""
    pair = Pair("openai", "gpt-5-codex", server, probe)
    ask = {"messages": [HumanMessage("go")], "tools": [tool("ls")]}
    streamed = {**ask, "stream": True}
    bodies = ["", "null", "[]", '"text"', "{", '{"output": 5}', '{"output": [1, null, {}]}', '{"output": [{"type": "message", "content": 5}]}',
              '{"output": [{"type": "function_call", "arguments": 5, "call_id": 1, "name": []}]}', '{"error": 5}',
              '{"output": [], "usage": {"input_tokens": 1e999}}', "[" * 5000]
    for body in bodies:
        for case, reply in ((ask, {"body": body}), (streamed, {"type": "text/event-stream", "body": f"data: {body}\n\n"})):
            server.script(reply)
            out = probe.run(pair.blood_case(case))
            check(f"responses hostile {body[:40]!r} stream={case.get('stream', False)}", "crash" not in out, out)
    good = response_stream([reasoned(), said("hello"), asked('{"path": "/"}')])["body"]
    rng = random.Random(7)
    for round in range(150):
        damaged = list(good)
        for _ in range(rng.randint(1, 8)):
            at = rng.randrange(len(damaged))
            damaged[at] = rng.choice(['"', "{", "}", "0", "-1", "null", "[]", "", ",", "\n", "e99"])
        server.script({"type": "text/event-stream", "body": "".join(damaged)})
        out = probe.run(pair.blood_case(streamed))
        check(f"responses fuzz {round}", "crash" not in out, out)


def redirects(server: Server, probe: Probe) -> None:
    for provider in ("openai", "anthropic"):
        pair = Pair(provider, "m", server, probe)
        reply = openai_reply({"content": "ok"}) if provider == "openai" else anthropic_reply([{"type": "text", "text": "ok"}])
        stream = openai_stream("{}", finish="stop") if provider == "openai" else anthropic_stream("{}")
        for status in (301, 302, 303, 307, 308):
            for streamed in (False, True):
                name = f"{provider} redirect {status} stream={streamed}"
                first = {"status": status, "headers": {"location": "/moved"}}
                second = stream if streamed else reply
                case = {"messages": [HumanMessage("x")], "tools": [tool("ls")], "stream": streamed}
                server.script(first, second)
                theirs = upstream(pair.client(), case)
                their_requests = [p for p, _, _ in server.requests]
                server.script(first, second)
                ours = probe.run(pair.blood_case(case))
                our_requests = [p for p, _, _ in server.requests]
                check(f"{name}: requests", our_requests == their_requests, (our_requests, their_requests))
                check(f"{name}: outcome", ("message" in ours) == ("message" in theirs), (ours, theirs))


def environment(server: Server, probe: Probe) -> None:
    reply = openai_reply({"content": "ok"})
    for provider, variables in {"openai": ("OPENAI_API_KEY", "OPENAI_BASE_URL", "/v1", "authorization", f"Bearer {KEY}"),
                                "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "", "x-api-key", KEY)}.items():
        key, base, path, header, value = variables
        server.script(reply if provider == "openai" else anthropic_reply([{"type": "text", "text": "ok"}]))
        case = {"provider": provider, "model": "m", "from_env": "yes", "request": {"messages": [{"role": "user", "content": "x"}]}}
        out = probe.run(case, {key: KEY, base: f"http://127.0.0.1:{server.server_port}{path}"})
        sent = server.requests[0][1].get(header) if server.requests else None
        check(f"{provider}: key and address from the environment", "message" in out and sent == value, out)
        out = probe.run(case, {key: ""})
        check(f"{provider}: a missing key is refused", "error" in out, out)
        out = probe.run(case, {key: KEY, f"{provider.upper()}_PROXY": "http://127.0.0.1:1"})
        check(f"{provider}: a proxy asked for by name is refused", out.get("error", {}).get("kind") == "NotPortedError", out)


def tls(probe: Probe, work: Path) -> None:
    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=work, check=True, capture_output=True)

    ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    openssl("req", "-x509", *ec, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2", "-subj", "/CN=test ca",
            "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign")
    openssl("req", *ec, "-keyout", "key.pem", "-out", "cert.csr", "-subj", "/CN=localhost")
    (work / "ext").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\n"
                              "extendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature\n")
    openssl("x509", "-req", "-in", "cert.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "cert.pem",
            "-days", "2", "-extfile", "ext")
    server = Server()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(work / "cert.pem", work / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    for provider in ("openai", "anthropic"):
        pair = Pair(provider, "m", server, probe, "https")
        pair.url = pair.url.replace("127.0.0.1", "localhost")
        reply = openai_reply({"content": "ok"}) if provider == "openai" else anthropic_reply([{"type": "text", "text": "ok"}])
        server.script(reply)
        out = probe.run(pair.blood_case({"messages": [HumanMessage("x")]}), {"PROBE_CA_FILE": str(work / "ca.pem")})
        check(f"{provider}: TLS with a trusted certificate", out.get("message", {}).get("content") == "ok", out)
        out = probe.run(pair.blood_case({"messages": [HumanMessage("x")]}))
        check(f"{provider}: TLS refuses an unknown certificate", "error" in out and len(server.requests) == 1, out)


def replay(probe: Probe) -> None:
    lines = [{"message": {"role": "assistant", "content": "first"}}, {"lane": "sub", "message": ["ai", "for the subagent"]},
             {"error": {"kind": "OpenAIRateLimitError", "message": "slow"}}]
    requests = [{"messages": [], "lane": lane} for lane in ("", "sub", "", "")]
    out = probe.run({"provider": "replay", "cassette": "\n".join(map(json.dumps, lines)), "requests": requests})
    got = [o.get("message", {}).get("content") or o.get("error", {}).get("kind") for o in out]
    check("replay: turns by lane, errors and the end",
          got == ["first", "for the subagent", "OpenAIRateLimitError", "ReplayExhaustedError"], out)
    for cassette in ("{", '{"lane": "x"}', "[1]"):
        out = probe.run({"provider": "replay", "cassette": cassette, "requests": requests})
        check(f"replay: refuses {cassette!r}", out.get("error", {}).get("kind") == "ValueError", out)


def main() -> int:
    for name in ("OPENAI_API_KEY", "OPENAI_API_BASE", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
                 "ANTHROPIC_API_URL", "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
        os.environ.pop(name, None)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        probe = Probe(work)
        server = Server()
        differential(server, probe)
        responses(server, probe)
        redirects(server, probe)
        redirect_forms(server, probe)
        hostile_responses(server, probe)
        fidelity(server, probe)
        hostile(server, probe)
        environment(server, probe)
        tls(probe, work)
        replay(probe)
    print(f"check_chat_models: {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
