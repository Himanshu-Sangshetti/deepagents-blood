#!/usr/bin/env python3
"""A scripted OpenAI-compatible server. No model, no network, no cost.

It picks the next reply from the number of tool results since the last user message, so every
client that runs the same scenario gets the same conversation.

    server.py [--port N] [--scenario files|tools|parallel] [--tasks N] [--delay SECONDS]

`GET /log` returns one entry per request (timings, messages); `POST /reset` clears it.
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


class Model(ThreadingHTTPServer):
    # 50 agents connect at once in the fan-out benchmark.
    request_queue_size = 512
    daemon_threads = True

    def __init__(self, port: int, scenario: str, tasks: int, delay: float) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.scenario = scenario
        self.tasks = tasks
        self.delay = delay
        self.log: list[dict] = []
        self.lock = threading.Lock()
        self.ids = itertools.count(1)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/v1"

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
        request = json.loads(body)
        messages = request.get("messages", [])
        time.sleep(self.server.delay)
        step = self.server.next_calls(messages)
        message: dict = {"role": "assistant", "content": step if isinstance(step, str) else None}
        if not isinstance(step, str):
            message["tool_calls"] = [
                {
                    "id": f"call_{next(self.server.ids)}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for name, args in step
            ]
        finish = "stop" if isinstance(step, str) else "tool_calls"
        base = {"id": "chatcmpl-fake", "created": 0, "model": request.get("model", "fake")}
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if request.get("stream"):
            delta = dict(message)
            if "tool_calls" in delta:
                delta["tool_calls"] = [{**call, "index": i} for i, call in enumerate(delta["tool_calls"])]
            chunks = [
                {"index": 0, "delta": delta, "finish_reason": None},
                {"index": 0, "delta": {}, "finish_reason": finish},
            ]
            events = [{**base, "object": "chat.completion.chunk", "choices": [chunk]} for chunk in chunks]
            text = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
            self.reply(text.encode(), "text/event-stream")
        else:
            choice = {"index": 0, "message": message, "finish_reason": finish}
            self.reply(json.dumps({**base, "object": "chat.completion", "choices": [choice], "usage": usage}).encode())
        entry = {"received": received, "sent": time.perf_counter(), "messages": messages}
        with self.server.lock:
            self.server.log.append(entry)


def start(scenario: str = "files", *, port: int = 0, tasks: int = 4, delay: float = 0.0) -> Model:
    """Serve on a background thread. `port=0` picks a free one."""
    model = Model(port, scenario, tasks, delay)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--scenario", choices=[*SCENARIOS, "parallel"], default="files")
    parser.add_argument("--tasks", type=int, default=4)
    parser.add_argument("--delay", type=float, default=0.0)
    args = parser.parse_args()
    Model(args.port, args.scenario, args.tasks, args.delay).serve_forever()


if __name__ == "__main__":
    main()
