#!/usr/bin/env python3
"""A scripted OpenAI-compatible server. No model, no network, no cost.

It picks the next reply from the number of tool results since the last user message, so every
client that runs the same scenario gets the same conversation.

    server.py [--port N] [--scenario files|tools|parallel|long] [--tasks N] [--delay SECONDS]

`long` reads one file `--tasks` times, a turn each. It neither parses nor logs the conversation, so that a benchmark of
a long run measures the client.

`GET /log` returns one entry per request (timings, messages); `POST /reset` clears it.

A test can pass `script` instead of a scenario: `{text: [step, ...]}`. A conversation follows the entry whose text is
in its latest user message. A step is the final text, or the list of `(tool, arguments)` to call. Call ids carry the
position in the script, so the model finds its place again after a summary or a resume.
"""

import argparse
import itertools
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SUBAGENT_MARK = "SUBAGENT_MARK"

SCENARIOS = {
    "files": [
        ("write_file", {"file_path": "/notes.txt", "content": "hello blood\n"}),
        ("read_file", {"file_path": "/notes.txt"}),
        ("ls", {"path": "/"}),
        ("edit_file", {"file_path": "/notes.txt", "old_string": "hello", "new_string": "hi"}),
    ],
    "tools": [
        ("glob", {"pattern": "*.txt"}),
        ("grep", {"pattern": "needle", "output_mode": "content"}),
        ("grep", {"pattern": "needle"}),
        ("read_file", {"file_path": "/a.txt", "offset": 1, "limit": 2}),
        ("ls", {"path": "/sub"}),
    ],
}

LONG_STEP = ("read_file", {"file_path": "/notes.txt"})

SUMMARY_MARK = "<messages>"
SUMMARY = "The user asked for a task. The work so far is in the conversation history."

Script = dict[str, list[str | list[tuple[str, dict]]]]


def script_step(script: Script, messages: list[dict]) -> tuple[str, str | list[tuple[str, dict]]]:
    """The id prefix and the content of the next scripted reply."""
    names = list(script)
    for message in reversed(messages):
        calls = message.get("tool_calls") or []
        if calls and calls[0]["id"].startswith("call_"):
            _, key, step, _ = calls[0]["id"].split("_")
            place = int(key), int(step) + 1
            break
        if message.get("role") == "user":
            text = str(message.get("content"))
            if SUMMARY_MARK in text:
                return "", SUMMARY
            found = [i for i, name in enumerate(names) if name in text]
            if found:
                place = found[0], 0
                break
    else:
        return "", "no script for this conversation"
    key, step = place
    steps = script[names[key]]
    return f"call_{key}_{step}", steps[step] if step < len(steps) else "finished"


def estimate_tokens(value: object) -> int:
    """Four characters to a token. Only for comparing two clients, not for billing."""
    return len(json.dumps(value, sort_keys=True, ensure_ascii=False)) // 4


class Model(ThreadingHTTPServer):
    # 50 agents connect at once in the fan-out benchmark.
    request_queue_size = 512
    daemon_threads = True

    def __init__(self, port: int, scenario: str, tasks: int, delay: float, script: Script | None = None) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.scenario = scenario
        self.tasks = tasks
        self.delay = delay
        self.script = script
        # Request number `hold_at` never gets a reply; `held` is set when it arrives, so a test can kill the client.
        self.hold_at = 0
        self.held = threading.Event()
        self.received = 0
        self.log: list[dict] = []
        self.connects: list[float] = []
        self.lock = threading.Lock()
        self.ids = itertools.count(1)

    def get_request(self):
        request, address = super().get_request()
        with self.lock:
            self.connects.append(time.perf_counter())
        return request, address

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/v1"

    def respond(self, request: dict) -> tuple[int, dict]:
        """The status and body of a non-streaming chat completion."""
        return 200, self.completion(request)

    def completion(self, request: dict) -> dict:
        messages = request.get("messages", [])
        prefix = ""
        if self.scenario == "long":
            step = [LONG_STEP] if request["turns"] < self.tasks else "finished"
        elif self.script is None:
            step = self.next_calls(messages)
        else:
            prefix, step = script_step(self.script, messages)
        message: dict = {"role": "assistant", "content": step if isinstance(step, str) else None}
        if not isinstance(step, str):
            message["tool_calls"] = [
                {
                    "id": f"{prefix}_{i}" if prefix else f"call_{next(self.ids)}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for i, (name, args) in enumerate(step)
            ]
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.script is not None:
            sent, got = estimate_tokens([messages, request.get("tools")]), estimate_tokens(message)
            usage = {"prompt_tokens": sent, "completion_tokens": got, "total_tokens": sent + got}
        choice = {"index": 0, "message": message, "finish_reason": "stop" if isinstance(step, str) else "tool_calls"}
        base = {"id": "chatcmpl-fake", "created": 0, "model": request.get("model", "fake")}
        return {**base, "object": "chat.completion", "choices": [choice], "usage": usage}

    def next_calls(self, messages: list[dict]) -> list[tuple[str, dict]] | str:
        """The tool calls to make next, or the final text."""
        start = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
        done = sum(m.get("role") == "tool" for m in messages[start:])
        if SUBAGENT_MARK in str(messages[start].get("content")):
            return [("ls", {"path": "/"})] if done == 0 else "sub done"
        if self.scenario == "parallel":
            if done:
                return "all done"
            return [
                ("task", {"description": f"{SUBAGENT_MARK} job {i}", "subagent_type": "general-purpose"})
                for i in range(self.tasks)
            ]
        steps = SCENARIOS[self.scenario]
        return [steps[done]] if done < len(steps) else "finished"


class Handler(BaseHTTPRequestHandler):
    server: Model
    protocol_version = "HTTP/1.1"
    # Without this a reply on a reused connection waits 40 ms for a delayed ACK. Real servers set it.
    disable_nagle_algorithm = True

    def log_message(self, *args: object) -> None:
        pass

    def reply(self, body: bytes, content_type: str = "application/json", status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/log":
            return self.reply(b"{}", status=404)
        with self.server.lock:
            self.reply(json.dumps(self.server.log).encode())

    def do_POST(self) -> None:
        received = time.perf_counter()
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/reset":
            with self.server.lock:
                self.server.log.clear()
            return self.reply(b"{}")
        # Every tool result carries this key, and nothing else in a `long` run does.
        request = {"turns": body.count(b'"tool_call_id"')} if self.server.scenario == "long" else json.loads(body)
        with self.server.lock:
            self.server.received += 1
            hold = self.server.received == self.server.hold_at
        entry = {"received": received, "messages": request.get("messages", []), "request": request, "held": hold}
        if hold:
            with self.server.lock:
                self.server.log.append(entry)
            self.close_connection = True
            return self.server.held.set()
        time.sleep(self.server.delay)
        status, completion = self.server.respond(request)
        if "sse" in completion:
            payload, content_type = completion["sse"].encode(), "text/event-stream"
        elif "events" in completion:
            text = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in completion["events"])
            payload, content_type = text.encode(), "text/event-stream"
        elif "deltas" in completion:
            chunks = [{"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in completion["deltas"]]
            if completion.get("choices") is not None:
                chunks = [{"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m", "choices": completion["choices"]}]
            text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            payload, content_type = text.encode(), "text/event-stream"
        elif status == 200 and request.get("stream"):
            choice = completion["choices"][0]
            delta = dict(choice["message"])
            if "tool_calls" in delta:
                delta["tool_calls"] = [{**call, "index": i} for i, call in enumerate(delta["tool_calls"])]
            chunks = [
                {"index": 0, "delta": delta, "finish_reason": None},
                {"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]},
            ]
            base = {key: completion[key] for key in ("id", "created", "model")}
            events = [{**base, "object": "chat.completion.chunk", "choices": [chunk]} for chunk in chunks]
            text = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
            payload, content_type = text.encode(), "text/event-stream"
        else:
            payload, content_type = json.dumps(completion).encode(), "application/json"
        entry |= {"sent": time.perf_counter(), "status": status, "completion": completion}
        # Logged before the reply, so a client that has its answer finds the request here.
        with self.server.lock:
            self.server.log.append(entry)
        self.reply(payload, content_type, status)


def start(scenario: str = "files", *, port: int = 0, tasks: int = 4, delay: float = 0.0, script: Script | None = None) -> Model:
    """Serve on a background thread. `port=0` picks a free one."""
    model = Model(port, scenario, tasks, delay, script)
    threading.Thread(target=model.serve_forever, args=(0.02,), daemon=True).start()
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--scenario", choices=[*SCENARIOS, "parallel", "long"], default="files")
    parser.add_argument("--tasks", type=int, default=4)
    parser.add_argument("--delay", type=float, default=0.0)
    args = parser.parse_args()
    Model(args.port, args.scenario, args.tasks, args.delay).serve_forever()


if __name__ == "__main__":
    main()
