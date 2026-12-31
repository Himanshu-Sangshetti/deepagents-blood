#!/usr/bin/env python3
"""Compare the Blood MCP client with `langchain-mcp-adapters`, then attack it.

Both sides run a real agent: tools from the same local MCP servers, a scripted OpenAI-compatible model on this machine
that records every request, and `create_agent`. The Blood side is the probe binary (`src/mcp_probe.blood`). No model is
called and no network is used, except that the first run installs the pinned adapters into `.upstream/mcp-venv`.

    python3 conformance/check_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
VENV = REPO / ".upstream" / "mcp-venv"
PINS = ["langchain-mcp-adapters==0.3.2", "mcp==1.30.0", "langchain==1.7.1", "langchain-openai==1.8.11"]
SERVER = str(REPO / "conformance" / "fake_mcp" / "server.py")
failures: list[str] = []


def install() -> None:
    """Re-run this script where the adapters are. They need an older `mcp` than upstream's lock file may bring."""
    python = VENV / "bin" / "python"
    ready = VENV / "ready"
    if not ready.exists() or ready.read_text() != "\n".join(PINS):
        subprocess.run(["uv", "venv", "-q", "--clear", "--python", "3.12", str(VENV)], check=True)
        subprocess.run(["uv", "pip", "install", "-q", "--python", str(python), *PINS], check=True)
        ready.write_text("\n".join(PINS))
    if Path(sys.prefix).resolve() != VENV.resolve():
        os.execv(python, [str(python), __file__, *sys.argv[1:]])


def check(name: str, ok: bool, detail: Any = "") -> None:
    if not ok:
        failures.append(name)
        print(f"FAIL {name}: {str(detail)[:900]}")


class Model:
    """An OpenAI-compatible model that asks for `calls` once, then says done."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        #: What an agent without the `task` tool asks for, when there is a subagent.
        self.helper_calls: list[tuple[str, dict]] = []
        self.requests: list[dict] = []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                model.requests.append(request)
                message: dict = {"role": "assistant", "content": "done"}
                calls = model.calls
                if model.helper_calls and "task" not in [t["function"]["name"] for t in request["tools"]]:
                    calls = model.helper_calls
                if not any(m["role"] == "tool" for m in request["messages"]) and calls:
                    message = {"role": "assistant", "content": None, "tool_calls": [
                        {"id": f"call_{i}", "type": "function",
                         "function": {"name": name, "arguments": json.dumps(args)}}
                        for i, (name, args) in enumerate(calls)
                    ]}
                body = json.dumps({
                    "id": "x", "object": "chat.completion", "created": 0, "model": "gpt-4.1-mini",
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # A run that fails closes its connection with the reply unread.
        self.server.handle_error = lambda *args: None
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def without_ids(content: Any) -> Any:
    if isinstance(content, list):
        for block in content:
            assert block["id"].startswith("lc_") and len(block["id"]) == 39, block
        return [{k: v for k, v in block.items() if k != "id"} for block in content]
    return content


def tool_view(message: dict) -> dict:
    return {
        "content": without_ids(message["content"]),
        "name": message["name"],
        "tool_call_id": message["tool_call_id"],
        "status": message["status"],
        "artifact": message.get("artifact"),
    }


def outcome(model: Model, messages: list[dict] | None, error: dict | None) -> dict:
    """What a run showed: the tools the model was offered, what it was sent back, and how the run ended."""
    return {
        "tools": model.requests[0].get("tools") if model.requests else None,
        "sent": [m for m in model.requests[1]["messages"] if m["role"] == "tool"] if len(model.requests) > 1 else [],
        "messages": [tool_view(m) for m in messages if m["type"] == "tool"] if messages else None,
        "error": error,
    }


def python_side(model: Model, servers: dict, calls: list, prefix: bool) -> dict:
    from langchain.agents import create_agent
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_openai import ChatOpenAI

    model.calls, model.requests = calls, []

    async def run() -> list:
        tools = await MultiServerMCPClient(servers, tool_name_prefix=prefix).get_tools()
        chat = ChatOpenAI(model="gpt-4.1-mini", base_url=model.url, api_key="unused", max_retries=0)
        state = await create_agent(chat, tools).ainvoke({"messages": [("user", "go")]})
        return [m.model_dump() for m in state["messages"]]

    try:
        return outcome(model, asyncio.run(run()), None)
    except BaseException as error:
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        return outcome(model, None, {"kind": type(error).__name__, "message": str(error)})


class Blood:
    def __init__(self, scratch: Path) -> None:
        self.scratch = scratch
        built = os.environ.get("DEEPAGENTS_MCP_PROBE")
        self.binary = Path(built) if built else scratch / "mcp-probe"
        if not built:
            subprocess.run(["blood", "build", "deepagents.mcp_probe.main", "-o", str(self.binary)], cwd=REPO, check=True,
                           stdout=subprocess.DEVNULL)

    def run(self, model: Model, servers: dict, calls: list, prefix: bool = False, env: dict | None = None,
            delegate: bool = False) -> dict:
        model.calls, model.requests = calls, []
        settings = self.scratch / "settings.json"
        settings.write_text(json.dumps({"mcpServers": servers, "url": model.url, "prefix": prefix, "delegate": delegate}))
        done = subprocess.run([str(self.binary), str(settings)], capture_output=True, text=True, timeout=120, env=env)
        try:
            out = json.loads(done.stdout)
        except ValueError:
            return {"tools": None, "sent": [], "messages": None,
                    "error": {"kind": "crash", "message": f"{done.returncode} {done.stderr[-600:]}"}}
        return outcome(model, out.get("messages"), out.get("error"))


def stdio(log: Path | None = None, mode: str = "", **more: Any) -> dict:
    env = {"MCP_FAKE_MODE": mode, **({"MCP_FAKE_LOG": str(log)} if log else {})}
    return {"transport": "stdio", "command": sys.executable, "args": [SERVER], "env": env, **more}


class Http:
    def __init__(self, log: Path, mode: str = "", **env: str) -> None:
        self.process = subprocess.Popen(
            [sys.executable, SERVER, "--http"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            env={**os.environ, "MCP_FAKE_MODE": mode, "MCP_FAKE_LOG": str(log), **env})
        self.port = int(self.process.stdout.readline())

    def server(self, path: str = "/mcp", **more: Any) -> dict:
        return {"transport": "streamable_http", "url": f"http://127.0.0.1:{self.port}{path}", **more}

    def close(self) -> None:
        self.process.kill()
        self.process.wait()


def received(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0] != "Z"
    except FileNotFoundError:
        return False


def compare(blood: Blood, model: Model, name: str, servers: dict, calls: list, prefix: bool = False) -> None:
    ours = blood.run(model, servers, calls, prefix)
    theirs = python_side(model, servers, calls, prefix)
    for part in ("tools", "sent", "messages", "error"):
        check(f"{name}: {part}", ours[part] == theirs[part], f"\n  blood  {json.dumps(ours[part])}\n  python {json.dumps(theirs[part])}")


def comparisons(blood: Blood, model: Model, scratch: Path) -> None:
    one = {"fake": stdio()}
    cases = ["text", "two", "none", "image", "links", "embedded", "error", "error-image", "error-empty", "echo",
             "noisy", "large"]
    for case in cases:
        compare(blood, model, f"stdio {case}", one, [("act", {"case": case})])
    for case in ["audio", "blob-without-type", "rpc-error", "die"]:
        compare(blood, model, f"stdio {case}", one, [("act", {"case": case})])
    compare(blood, model, "stdio arguments", one,
            [("rich", {"case": "echo", "title": "t", "runtime": 1, "more": [1.5, None, {"a": "é"}]})])
    compare(blood, model, "stdio several calls", one,
            [("act", {"case": "text"}), ("undescribed", {}), ("act", {"case": "error"}), ("bare", {"__arg1": "x"})])
    compare(blood, model, "a tool that does not exist", one, [("nope", {})])
    compare(blood, model, "typed without structured content", one, [("typed", {"case": "text"})])
    compare(blood, model, "typed with structured content", one, [("typed", {"case": "two"})])
    compare(blood, model, "typed error", one, [("typed", {"case": "error"})])
    compare(blood, model, "two prefixed servers", {"a": stdio(), "b": stdio(mode="paged")},
            [("a_act", {"case": "text"}), ("b_act", {"case": "two"})], prefix=True)
    for mode in ["", "sse", "stateless"]:
        log = scratch / f"http-{mode}.jsonl"
        http = Http(log, mode)
        try:
            for case in ["text", "two", "error", "embedded", "large", "rpc-error"]:
                compare(blood, model, f"http {mode or 'json'} {case}", {"web": http.server()}, [("act", {"case": case})])
        finally:
            http.close()


def fails(blood: Blood, model: Model, name: str, servers: dict, calls: list, kind: str, message: str) -> None:
    started = time.monotonic()
    got = blood.run(model, servers, calls)
    error = got["error"] or {}
    check(name, error.get("kind") == kind and message in error.get("message", ""), got)
    check(f"{name}: promptly", time.monotonic() - started < 30, time.monotonic() - started)


def hostile(blood: Blood, model: Model, scratch: Path) -> None:
    act = lambda case: [("act", {"case": case})]
    short = {"fake": stdio(timeout_ms=1500)}
    fails(blood, model, "hung call", short, act("hang"), "McpError", "Waited 1.5 seconds.")
    fails(blood, model, "silent handshake", {"fake": stdio(mode="mute", timeout_ms=1500)}, [], "McpError", "Timed out")
    fails(blood, model, "a server that stops reading", {"fake": stdio(mode="deaf", timeout_ms=1500)},
          [("act", {"case": "echo", "blob": "z" * (4 << 20)})], "McpError", "Timed out")
    # Not compared: in a fresh session the SDK lists the tools after a call, which such a server no longer answers.
    for mode in ["", "slow-exit"]:
        got = blood.run(model, {"fake": stdio(mode=mode)}, act("last-words") + act("text") + act("two"))
        check(f"a server that exits after answering is started again {mode}",
              got["error"] is None and len(got["sent"]) == 3, got)
    started = time.monotonic()
    fails(blood, model, "calls waiting on a hung server", short, act("hang") * 8, "McpError", "Waited 1.5 seconds.")
    check("waiting calls do not add up", time.monotonic() - started < 6, time.monotonic() - started)
    started = time.monotonic()
    got = blood.run(model, {"fake": stdio(mode="no-ping")}, act("text") * 3)
    check("a server that ignores pings is asked once", got["error"] is None and time.monotonic() - started < 9, got)
    fails(blood, model, "old protocol", {"fake": stdio(mode="old-version")}, [], "RuntimeError", "1999-01-01")
    fails(blood, model, "endless pages", {"fake": stdio(mode="endless")}, [], "RuntimeError", "1000 iterations")
    fails(blood, model, "exploding schema", {"fake": stdio(mode="recursive")}, [], "ValueError", "too large")
    fails(blood, model, "a definition copied many times", {"fake": stdio(mode="copied")}, [], "ValueError", "too large")
    fails(blood, model, "pages that add up", {"fake": stdio(mode="bloated")}, [], "McpError", "larger than")
    fails(blood, model, "a reply nested too deeply", {"fake": stdio()}, act("deep"), "McpError", "nested deeper")
    started = time.monotonic()
    got = blood.run(model, {"fake": stdio(mode="many-refs", timeout_ms=5000)}, [])
    check("many references convert quickly", got["error"] is None and time.monotonic() - started < 10, got["error"])
    fails(blood, model, "dangling reference", {"fake": stdio(mode="dangling")}, [], "KeyError", "not found")
    fails(blood, model, "oversized message", {"fake": stdio()}, act("huge"), "McpError", "larger than")
    fails(blood, model, "content of the wrong shape", {"fake": stdio()}, act("wrong-shape"), "ValueError", "content")
    fails(blood, model, "unknown content", {"fake": stdio()}, act("unknown-type"), "ValueError", "hologram")
    fails(blood, model, "missing command", {"fake": {"command": "/no/such/server", "args": []}}, [],
          "FileNotFoundError", "/no/such/server")
    fails(blood, model, "exits at once", {"fake": {"command": "/bin/true", "args": []}}, [], "McpError", "Connection closed")
    fails(blood, model, "never stops printing", {"fake": {"command": "/usr/bin/yes", "args": [], "timeout_ms": 1500}},
          [], "McpError", "Timed out")
    fails(blood, model, "unreachable", {"web": {"url": "http://127.0.0.1:9/mcp"}}, [], "ConnectError", "")
    fails(blood, model, "no transport", {"x": {}}, [], "ValueError", "Missing 'transport' key")
    fails(blood, model, "sse transport", {"x": {"transport": "sse", "url": "http://x"}}, [], "NotPortedError", "sse")

    # A second server that fails to start must not leave the first running, and a server that ignores a closed stdin,
    # with a child of its own holding the pipes, is killed with that child.
    log = scratch / "linger.jsonl"
    for name, servers in {
        "a server that lingers": {"fake": stdio(log, "lingering")},
        "a failure to connect": {"fake": stdio(log, "lingering"), "gone": {"command": "/no/such", "args": []}},
    }.items():
        log.unlink(missing_ok=True)
        blood.run(model, servers, act("text"))
        lines = received(log)
        pids = {line["pid"] for line in lines} | {line["params"]["child"] for line in lines if line.get("method") == "child"}
        time.sleep(0.2)
        check(f"{name}: processes are gone", len(pids) == 2 and not any(map(alive, pids)), pids)

    log = scratch / "env.jsonl"
    env = {**os.environ, "SECRET_OF_THE_PARENT": "no", "WANTED": "yes"}
    server = {"command": "/bin/sh", "args": ["-c", f'env > {scratch}/env.txt; exec {sys.executable} {SERVER}'],
              "env": {"GIVEN": "a-${WANTED}-${UNSET_X}"}}
    blood.run(model, {"fake": server}, [], env=env)
    seen = (scratch / "env.txt").read_text()
    check("environment", "GIVEN=a-yes-${UNSET_X}" in seen and "SECRET_OF_THE_PARENT" not in seen and "PATH=" in seen, seen)

    log = scratch / "noisy.jsonl"
    blood.run(model, {"fake": stdio(log)}, act("noisy"))
    answers = {line["id"]: line for line in received(log) if "method" not in line}
    check("a server's ping is answered", answers.get("p", {}).get("result") == {}, answers)
    check("a server's sampling request is refused",
          answers.get("s", {}).get("error") == {"code": -32600, "message": "Sampling not supported"}, answers)

    log = scratch / "http.jsonl"
    other_log = scratch / "other.jsonl"
    other = Http(other_log)
    http = Http(log, "sse", MCP_FAKE_ELSEWHERE=f"http://127.0.0.1:{other.port}/mcp")
    try:
        web = {"web": http.server(headers={"Authorization": "Bearer tok-123"})}
        fails(blood, model, "http 500", web, act("500"), "HTTPStatusError", "Server error '500'")
        fails(blood, model, "http 401", web, act("401"), "HTTPStatusError", "Client error '401'")
        fails(blood, model, "expired session", web, act("expired"), "McpError", "Session terminated")
        fails(blood, model, "http content type", web, act("html"), "McpError", "Unexpected content type: text/html")
        fails(blood, model, "stream cut off", web, act("cut"), "McpError", "Connection closed")
        fails(blood, model, "stream stalls", {"web": http.server(timeout_ms=1500)}, act("stall"), "McpError", "Timed out")
        fails(blood, model, "oversized http reply", web, act("huge"), "McpError", "larger than")
        fails(blood, model, "redirect loop", {"web": http.server("/loop")}, [], "TooManyRedirects", "redirects")
        fails(blood, model, "redirect to another server",
              {"web": http.server("/elsewhere", headers={"Authorization": "Bearer tok-123"})}, [], "HTTPStatusError", "307")
        check("credentials do not follow a redirect elsewhere", not received(other_log), received(other_log))
        log.unlink()
        got = blood.run(model, {"web": http.server("/moved", headers={"Authorization": "Bearer tok-123"})}, act("noisy"))
        check("a redirect within the server is followed", got["error"] is None, got)
        lines = received(log)
        direct = [line for line in lines if line.get("path") == "/moved"]
        later = [line for line in direct if line.get("method") != "initialize"]
        check("headers", all(line["headers"].get("authorization") == "Bearer tok-123" for line in lines), lines)
        check("session and version are sent back", later and all(
            line["headers"].get("mcp-session-id") == "s-1" and line["headers"].get("mcp-protocol-version") == "2025-11-25"
            for line in later), later)
        check("the session is ended", lines[-1]["verb"] == "DELETE", lines[-1])
        check("a ping over HTTP is answered", any(line.get("id") == "p" and line.get("result") == {} for line in lines), lines)
    finally:
        http.close()
        other.close()


def delegated(blood: Blood, model: Model, scratch: Path) -> None:
    log = scratch / "delegated.jsonl"
    model.helper_calls = [("act", {"case": "text"})]
    got = blood.run(model, {"fake": stdio(log)}, [("task", {"description": "do", "subagent_type": "helper"})], delegate=True)
    model.helper_calls = []
    calls = [line for line in received(log) if line.get("method") == "tools/call"]
    check("a subagent reaches the MCP tools", got["error"] is None and len(calls) == 1 and len(model.requests) == 4, got)


def scripted_task(blood: Blood, model: Model, scratch: Path) -> None:
    """The `mcp_tool_call` task of conformance/scripted, with its server, calls and check."""
    sys.path.insert(0, str(REPO / "conformance" / "scripted"))
    from tasks import TASKS, mcp_check

    task = next(t for t in TASKS if t.name == "mcp_tool_call")
    [turns] = task.script.values()
    log = scratch / "desk.jsonl"
    server = {"command": sys.executable, "args": [str(REPO / "conformance" / "scripted" / "mcp_server.py"), str(log)]}
    calls = [call for turn in turns for call in turn]
    compare(blood, model, "scripted mcp_tool_call", {"desk": {"transport": "stdio", **server}}, calls)
    log.unlink()
    blood.run(model, {"desk": server}, calls)

    class Outcome:
        mcp_calls = received(log)

    for claim, held in mcp_check(Outcome()).items():
        check(f"scripted mcp_tool_call: {claim}", held, Outcome.mcp_calls)


def main() -> int:
    install()
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        blood = Blood(scratch)
        model = Model()
        comparisons(blood, model, scratch)
        hostile(blood, model, scratch)
        delegated(blood, model, scratch)
        scripted_task(blood, model, scratch)
    print(f"check_mcp: {len(failures)} failures" if failures else "check_mcp: ok")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
