#!/usr/bin/env python3
"""Compare the Blood async subagents with upstream's over HTTP, then attack the Blood client.

Both sides run the five tools, the pull hook and the parent notifier against the same fake Agent Protocol server on this
machine: upstream with `langgraph_sdk`, Blood with the probe binary (`src/async_probe.blood`) and its own HTTP layer.
Their answers and the requests the server saw must match. No model is called and no network is used.

    .venv/bin/python conformance/check_async_subagents.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
UPSTREAM = REPO / ".upstream" / "repo" / "libs" / "deepagents"

# Runs in a process of its own, where `deepagents` is upstream's package.
DRIVER = r"""
import asyncio, json, sys
from unittest.mock import patch
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage
from langgraph.types import Command
from langgraph_sdk import get_client
from deepagents.middleware import _parent_notifier, async_subagents as upstream

async def one(call, url):
    params = call["params"]
    specs = params.get("specs")
    if call["name"] == "hook":
        middleware = upstream.AsyncSubAgentMiddleware(async_subagents=specs)
        update = await middleware.abefore_model({"async_tasks": params["tasks"]}, None)
        if update is None:
            return None
        out = {}
        if "async_tasks" in update:
            out["tasks"] = update["async_tasks"]
        if "messages" in update:
            out["pulled"] = update["messages"]
        return out
    if call["name"] == "report":
        config = {"configurable": params["configurable"], "metadata": params["metadata"]}
        notifier = _parent_notifier._ParentNotifierMiddleware()
        real = upstream.get_client
        with patch.object(_parent_notifier, "get_config", return_value=config), patch.object(upstream, "get_client", lambda: real(url=url, headers=None)):
            if params.get("error"):
                async def failing(_request):
                    raise type(params["error"], (Exception,), {})("secret")
                try:
                    await notifier.awrap_model_call(type("R", (), {"runtime": type("T", (), {"context": params["context"]})})(), failing)
                except Exception:
                    pass
            else:
                state = {"messages": [AIMessage(content=m["content"]) for m in params["values"]["messages"]]}
                await notifier.aafter_agent(state, type("T", (), {"context": params["context"]})())
        return None
    rt = params["runtime"]
    state = {"async_tasks": rt["tasks"]}
    if rt.get("turn_calls"):
        state["messages"] = [AIMessage(content="", tool_calls=rt["turn_calls"])]
    runtime = ToolRuntime(state=state, context=rt.get("context"), tool_call_id=rt["call_id"], store=None,
                          stream_writer=lambda _: None,
                          config={"configurable": rt.get("configurable", {}), "metadata": rt.get("metadata", {})})
    tools = dict(zip(("start", "check", "update", "cancel", "list"), upstream._build_async_subagent_tools(specs)))
    args = {k: v for k, v in params.items() if k not in ("specs", "runtime", "messages")}
    tool = tools[call["name"]]
    reply = tool.func(runtime=runtime, **args) if rt.get("sync") else await tool.coroutine(runtime=runtime, **args)
    if isinstance(reply, Command):
        return {"content": reply.update["messages"][0].content, "tasks": reply.update["async_tasks"]}
    return {"text": reply}

call, url = json.loads(sys.stdin.read())
print(json.dumps({"result": asyncio.run(one(call, url))}))
"""

failures: list[str] = []


def check(name: str, ok: bool, detail: Any = "") -> None:
    if not ok:
        failures.append(f"{name}: {detail}")
        print(f"FAIL {name}: {detail}")


class Server:
    """Enough of an Agent Server: threads with a status and a last message, runs with a status, and a log."""

    def __init__(self) -> None:
        self.reset()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: Any) -> None:
                pass

            def do_GET(self) -> None:
                owner.serve(self, "GET")

            def do_POST(self) -> None:
                owner.serve(self, "POST")

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, *_args: Any) -> None:  # A client that is refused or gives up resets.
                pass

        self.http = Quiet(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"

    def reset(self) -> None:
        self.threads: dict[str, dict] = {"lead": {"status": "idle"}}
        self.runs: dict[str, list[dict]] = {}
        self.log: list[tuple] = []
        self.hostile: tuple[int, bytes] | None = None
        self.delay = 0.0
        self.count = 0

    def serve(self, request: BaseHTTPRequestHandler, method: str) -> None:
        length = int(request.headers.get("content-length") or 0)
        raw = request.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        headers = {k: request.headers.get(k) for k in ("x-auth-scheme", "x-api-key", "x-team")}
        self.log.append((method, request.path, body, headers))
        time.sleep(self.delay)
        status, answer = self.hostile or self.answer(method, request.path, body)
        payload = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        try:
            request.send_response(status)
            request.send_header("content-type", "application/json")
            request.send_header("content-length", str(len(payload)))
            request.end_headers()
            request.wfile.write(payload)
        except OSError:  # The client gave up.
            pass

    def answer(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        route, _, _query = path.partition("?")
        parts = route.strip("/").split("/")
        if method == "POST" and parts == ["threads"]:
            self.count += 1
            thread = f"thread-{self.count}"
            self.threads[thread] = {"status": "busy", "metadata": body.get("metadata")}
            return 200, {"thread_id": thread}
        if parts == ["threads", "search"]:
            thread = self.threads.get(body["ids"][0])
            if thread is None:
                return 200, []
            found = {"thread_id": body["ids"][0], **{k: thread[k] for k in body["select"] if k in thread}}
            if body.get("extract"):
                found["extracted"] = {"last_message": thread.get("last")}
            return 200, [found]
        thread = parts[1]
        if thread not in self.threads:
            return 404, {"detail": f"Thread {thread} not found"}
        if len(parts) == 2:
            return 200, {"thread_id": thread, **self.threads[thread]}
        runs = self.runs.setdefault(thread, [])
        if len(parts) == 3 and method == "POST":
            self.count += 1
            run = {"run_id": f"run-{self.count}", "status": "pending" if body.get("multitask_strategy") == "enqueue" else "running"}
            runs.insert(0, run)
            return 200, run
        if len(parts) == 3:
            return 200, runs[:1]
        run = next((r for r in runs if r["run_id"] == parts[3]), None)
        if run is None:
            return 404, {"message": "Run not found"}
        if len(parts) == 5:
            run["status"] = "interrupted"
            return 200, None
        return 200, run

    def finish(self, thread: str, content: Any, status: str = "success", **more: Any) -> None:
        self.runs[thread][0].update({"status": status, **more})
        self.threads[thread].update({"status": "idle", "last": {"type": "ai", "content": content}})

    def pause(self, thread: str) -> None:
        self.runs[thread][0]["status"] = "success"
        self.threads[thread].update({"status": "interrupted", "interrupts": {"task": [{"id": "q", "value": "Which repo? <é>"}]}})


class Upstream:
    def __init__(self, scratch: Path, env: dict[str, str]) -> None:
        self.driver = scratch / "driver" / "drive.py"
        self.driver.parent.mkdir()
        self.driver.write_text(DRIVER)
        self.env = {**env, "PYTHONPATH": str(UPSTREAM)}

    def __call__(self, call: dict, url: str) -> Any:
        done = subprocess.run([sys.executable, str(self.driver)], input=json.dumps([call, url]), capture_output=True,
                              text=True, timeout=60, env=self.env, cwd=self.driver.parent)
        if done.returncode:
            return {"crash": done.stderr[-800:]}
        return json.loads(done.stdout)["result"]


class Blood:
    def __init__(self, scratch: Path, env: dict[str, str]) -> None:
        self.scratch = scratch
        self.env = env
        built = os.environ.get("DEEPAGENTS_ASYNC_PROBE")
        self.binary = Path(built) if built else scratch / "async-probe"
        if not built:
            subprocess.run(["blood", "build", "deepagents.async_probe.main", "-o", str(self.binary)], cwd=REPO, check=True,
                           stdout=subprocess.DEVNULL)

    def raw(self, call: dict, url: str, **env: str) -> dict:
        calls = self.scratch / "calls.json"
        calls.write_text(json.dumps([call]))
        done = subprocess.run([str(self.binary), str(calls)], capture_output=True, text=True, timeout=60,
                              env={**self.env, "LOCAL_URL": url, **env})
        try:
            return json.loads(done.stdout)
        except ValueError:
            return {"crash": f"{done.returncode} {done.stderr[-600:]}"}

    def __call__(self, call: dict, url: str) -> Any:
        out = self.raw(call, url)
        return out["result"] if "result" in out else out


def normal(value: Any) -> Any:
    """Times of day differ between the two runs, and nothing else may."""
    return json.loads(re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", "<now>", json.dumps(value)))


def runtime(tasks: dict, call_id: str = "call", **more: Any) -> dict:
    return {"tasks": tasks, "call_id": call_id, "configurable": {"thread_id": "lead"}, "metadata": {"assistant_id": "lead-agent"}, **more}


def scenario(side: Any, server: Server) -> list[tuple[str, Any, Any]]:
    """One story of a lead and its tasks. Each step: its name, the answer, and the requests the server saw."""
    server.reset()
    spec = {"name": "helper", "description": "Helps.", "graph_id": "graph", "url": server.url, "headers": {"x-team": "eng"}}
    queue = {**spec, "name": "queue", "update_strategy": "enqueue", "webhook": "http://hook.invalid/x"}
    specs = [spec, queue]
    tasks: dict = {}
    seen: list[tuple[str, Any, Any]] = []

    def step(name: str, tool: str, **params: Any) -> Any:
        server.log.clear()
        answer = side({"name": tool, "params": {"specs": specs, **params}}, server.url)
        if isinstance(answer, dict) and "tasks" in answer:
            tasks.update(answer["tasks"])
        log = list(server.log)
        if tool in ("list", "hook"):
            log.sort(key=json.dumps)
        seen.append((name, normal(answer), normal(log)))
        return answer

    def run(name: str, tool: str, sync: bool = False, context: Any = None, **params: Any) -> Any:
        return step(name, tool, runtime=runtime(tasks, f"call-{name}", sync=sync, context=context), **params)

    run("start", "start", description="look <here> é", subagent_type="helper")
    run("start-queue", "start", sync=True, context={"team": "a"}, description="second", subagent_type="queue")
    run("unknown-type", "start", description="x", subagent_type="nobody")
    first, second = list(tasks)
    run("check-running", "check", task_id=f" {first} ")
    run("check-unknown", "check", task_id="nothing 'here'")
    run("list", "list")
    run("update-queued", "update", task_id=second, message="also this")
    run("update-queued-again", "update", task_id=second, message="and this")
    run("update", "update", task_id=first, message="instead")
    server.finish(first, "done <tag> & é 漢")
    step("pull-success", "hook", hook="abefore_model", tasks=tasks)
    run("check-success", "check", sync=True, task_id=first)
    server.finish(first, [{"type": "text", "text": "chart"}, {"type": "image", "base64": "aGk=", "mime_type": "image/png"}])
    run("check-image", "check", task_id=first)
    server.finish(first, "", status="error", error="boom: stack")
    run("check-error", "check", task_id=first)
    server.pause(second)
    step("pull-waiting", "hook", hook="abefore_model", tasks=tasks)
    run("check-waiting", "check", task_id=second)
    run("list-waiting", "list", status_filter="waiting")
    run("cancel-waiting", "cancel", task_id=second)
    run("list-none", "list", status_filter="pending")
    run("start-third", "start", description="third", subagent_type="queue")
    third = list(tasks)[-1]
    run("queue-third", "update", task_id=third, message="more")
    run("cancel-queued", "cancel", task_id=third)
    server.threads.pop(first)
    tasks[first]["status"] = "running"
    run("check-gone", "cancel", task_id=first)

    report = {"configurable": {"thread_id": "child", "deepagents_parent": {"thread_id": "lead", "assistant_id": "lead-agent"}},
              "metadata": {"run_id": "child-run", "graph_id": "g"}, "context": {"team": "a"}}
    step("report-success", "report", **report, values={"messages": [{"type": "ai", "content": "x" * 90_000 + "</result>"}]})
    step("report-failure", "report", **report, error="ValueError")
    server.threads["lead"]["status"] = "busy"
    step("report-busy", "report", **report, values={"messages": [{"type": "ai", "content": "late"}]})
    return seen


def compare(blood: Blood, upstream: Upstream, server: Server) -> int:
    theirs, ours = scenario(upstream, server), scenario(blood, server)
    for (name, answer, log), (_, our_answer, our_log) in zip(theirs, ours, strict=True):
        check(f"{name}: upstream ran", not (isinstance(answer, dict) and "crash" in answer), answer)
        if name.startswith("report"):
            # Upstream's hook returns nothing; Blood says whether it woke the parent, which the requests show.
            answer = any(method == "POST" and path.endswith("/runs") for method, path, *_ in log)
        # A server error's text carries the SDK's exception wording; the message before it must match.
        check(f"{name}: answer", our_answer == answer, f"\n  upstream {json.dumps(answer)[:700]}\n  blood    {json.dumps(our_answer)[:700]}")
        check(f"{name}: requests", our_log == log, f"\n  upstream {json.dumps(log)[:700]}\n  blood    {json.dumps(our_log)[:700]}")
    return len(theirs)


def attack(blood: Blood, upstream: Upstream, server: Server) -> None:
    spec = {"name": "helper", "description": "Helps.", "graph_id": "graph", "url": server.url}
    task = {"task_id": "t", "agent_name": "helper", "thread_id": "t", "run_id": "r", "status": "running", "last_updated_at": "old"}
    start = {"name": "start", "params": {"specs": [spec], "description": "x", "subagent_type": "helper", "runtime": runtime({})}}
    check_call = {"name": "check", "params": {"specs": [spec], "task_id": "t", "runtime": runtime({"t": task})}}
    pull = {"name": "hook", "params": {"specs": [spec], "hook": "abefore_model", "tasks": {"t": task}, "budget_ms": 200}}
    for status, body in [(200, b"not json"), (200, b""), (200, b"[1]"), (200, b"{}"), (500, b"<html>"), (429, b'{"error":{"message":"slow"}}'),
                         (302, b""), (200, b"[" * 100_000), (200, b'"' + b"a" * 20_000_000 + b'"')]:
        for call in (start, check_call, pull):
            server.reset()
            server.hostile = (status, body)
            out = blood.raw(call, server.url)
            check(f"hostile {status} {body[:12]!r} {call['name']}", "crash" not in out, out)
    cancel = {"name": "cancel", "params": {"specs": [spec], "task_id": "t", "runtime": runtime({"t": task})}}
    for body in (b"not json", b"<html><body>Sign in</body></html>"):
        for side_name, side in (("upstream", upstream), ("blood", blood)):
            server.reset()
            server.hostile = (200, body)
            out = side(cancel, server.url)
            # The parser's own wording follows the prefix and differs.
            check(f"{side_name}: a cancel reply {body[:12]!r} leaves the task running",
                  list(out) == ["text"] and out["text"].startswith("Failed to cancel run: "), out)
    check_task = {"name": "check", "params": {"specs": [spec], "task_id": "t", "runtime": runtime({"t": task})}}
    for side_name, side in (("upstream", upstream), ("blood", blood)):
        server.reset()
        server.hostile = (200, b'{"status":"\xff"}')
        out = side(check_task, server.url)
        check(f"{side_name}: a reply that is not UTF-8 is a failed check", list(out) == ["text"] and out["text"].startswith("Failed to get run status: "), out)
    server.reset()
    server.hostile = (401, b'{"detail": "no such key fake-key"}')
    out = json.dumps(blood.raw(start, server.url))
    check("an error body cannot repeat the key", "no such key ***" in out and "fake-key" not in out, out)
    server.reset()
    server.delay = 2.0
    began = time.monotonic()
    out = blood.raw(pull, server.url)
    check("a silent server does not hold up the model", out == {"result": None} and time.monotonic() - began < 1.5, out)
    server.reset()
    out = blood.raw({**start, "params": {**start["params"], "specs": [{**spec, "headers": {"x-api-key": "k"}}]}}, server.url)
    check("a reserved header is refused", "reserved header" in json.dumps(out), out)
    out = blood.raw({**start, "params": {**start["params"], "specs": [{**spec, "headers": {"x-team": "a\r\nb: c"}}]}}, server.url)
    check("a header cannot inject another", "Failed to launch" in json.dumps(out) and not server.log, out)
    out = blood.raw({**start, "params": {**start["params"], "specs": [{**spec, "url": "http://127.0.0.1:1"}]}}, server.url)
    check("nothing listening", "Failed to launch async subagent 'helper': Connection error." in json.dumps(out), out)


def main() -> int:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY") and not k.lower().endswith("_proxy")}
    env.update({"LANGGRAPH_API_KEY": "fake-key", "LANGSMITH_TRACING": "false"})
    server = Server()
    with tempfile.TemporaryDirectory() as scratch:
        blood = Blood(Path(scratch), env)
        upstream = Upstream(Path(scratch), env)
        steps = compare(blood, upstream, server)
        attack(blood, upstream, server)
    print(f"async subagents: {steps} steps compared with upstream, {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
