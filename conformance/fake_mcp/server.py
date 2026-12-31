#!/usr/bin/env python3
"""A local MCP server for conformance/check_mcp.py, on stdio or streamable HTTP, well behaved or hostile.

Every tool takes `case`, which picks what the server does with the call. `MCP_FAKE_MODE` picks how it behaves before
any call, and `MCP_FAKE_LOG` is a file that gets one JSON line per message received.

    server.py                stdio
    server.py --http         serves on a free port, printed on the first line
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PNG = "aGk="
SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "Arguments",
    "description": "The schema's own words",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "case": {"type": "string", "title": "Case", "default": "echo"},
        "title": {"type": "string", "title": "Title"},
        "open": {"type": "object"},
        "linked": {"$ref": "#/$defs/Node"},
        "both": {"$ref": "#/$defs/Leaf", "description": "overridden", "title": "gone"},
        "list": {"type": "array", "items": {"$ref": "#/$defs/Leaf"}},
        "escaped": {"$ref": "#/$defs/a~1b%20c"},
    },
    "required": ["case"],
    "$defs": {
        "Node": {"type": "object", "title": "Node", "properties": {"next": {"$ref": "#/$defs/Node"}}},
        "Leaf": {"type": "integer", "title": "Leaf", "description": "a leaf"},
        "a/b c": {"type": "boolean"},
    },
}
SIMPLE = {"type": "object", "properties": {"case": {"type": "string"}}}
TOOLS = [
    {"name": "rich", "description": "  Has a\n  rich schema.  ", "inputSchema": SCHEMA},
    {"name": "undescribed", "inputSchema": {"type": "object", "description": "From the schema", "properties": {}}},
    {"name": "bare", "description": "No type.", "inputSchema": {}},
    {"name": "act", "title": "Act", "description": "Acts.", "inputSchema": SIMPLE, "annotations": {"readOnlyHint": True}},
    {"name": "typed", "description": "Promises structured content.", "inputSchema": SIMPLE,
     "outputSchema": {"type": "object"}},
]

CONTENT = {
    "text": [{"type": "text", "text": "héllo ☃\n\"quoted\"", "annotations": {"priority": 1}}],
    "two": [{"type": "text", "text": "one"}, {"type": "text", "text": "two"}],
    "none": [],
    "image": [{"type": "image", "data": PNG, "mimeType": "image/png"}],
    "links": [
        {"type": "resource_link", "uri": "file:///a.txt", "name": "a"},
        {"type": "resource_link", "uri": "HTTPS://Example.COM", "name": "b", "mimeType": "image/png"},
        {"type": "resource_link", "uri": "https://example.com/x?q=1", "name": "c", "mimeType": ""},
    ],
    "embedded": [
        {"type": "resource", "resource": {"uri": "file:///a", "text": "inside"}},
        {"type": "resource", "resource": {"uri": "file:///b", "blob": PNG, "mimeType": "application/pdf"}},
        {"type": "resource", "resource": {"uri": "file:///c", "blob": PNG, "mimeType": "image/png"}},
    ],
}


class Silent(Exception):
    """No reply to this message."""


def reply(message: dict, result=None, error=None) -> dict:
    body = {"result": result} if error is None else {"error": error}
    return {"jsonrpc": "2.0", "id": message["id"], **body}


def record(message: dict) -> None:
    if path := os.environ.get("MCP_FAKE_LOG"):
        with open(path, "a", encoding="utf-8") as log:
            log.write(json.dumps({"pid": os.getpid(), **message}) + "\n")


def answer(message: dict) -> dict:
    mode = os.environ.get("MCP_FAKE_MODE", "")
    method, params = message["method"], message.get("params") or {}
    if method == "initialize":
        if mode == "mute":
            raise Silent
        version = "1999-01-01" if mode == "old-version" else params["protocolVersion"]
        info = {"name": "fake", "version": "1"}
        return reply(message, {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": info})
    if method == "tools/list":
        if mode == "endless":
            return reply(message, {"tools": [], "nextCursor": "again"})
        if mode in ("copied", "many-refs"):
            count = 2000 if mode == "copied" else 30000
            leaf = {"type": "string", **({"description": "x" * 1_000_000} if mode == "copied" else {})}
            defs = {"L": leaf, "pad": {"enum": list(range(200_000 if mode == "many-refs" else 1))}}
            properties = {f"p{i}": {"$ref": "#/$defs/L"} for i in range(count)}
            schema = {"type": "object", "properties": properties, "$defs": defs}
            return reply(message, {"tools": [{"name": "act", "inputSchema": schema}]})
        if mode == "bloated":
            tool = {"name": "act", "description": "x" * (4 << 20), "inputSchema": SIMPLE}
            return reply(message, {"tools": [tool], "nextCursor": "again"})
        if mode == "recursive":
            twice = {"type": "object", "properties": {"a": {"$ref": "#/$defs/N0"}}, "$defs": {}}
            for i in range(40):
                after = {"$ref": f"#/$defs/N{i + 1}"}
                twice["$defs"][f"N{i}"] = {"type": "object", "properties": {"a": after, "b": after}}
            twice["$defs"]["N40"] = {"type": "string"}
            return reply(message, {"tools": [{"name": "act", "inputSchema": twice}]})
        if mode == "dangling":
            schema = {"type": "object", "properties": {"a": {"$ref": "#/$defs/Missing"}}}
            return reply(message, {"tools": [{"name": "act", "inputSchema": schema}]})
        if mode == "paged":
            at = int(params.get("cursor", "0"))
            next_cursor = {"nextCursor": str(at + 2)} if at + 2 < len(TOOLS) else {"nextCursor": ""}
            return reply(message, {"tools": TOOLS[at : at + 2], **next_cursor})
        return reply(message, {"tools": TOOLS})
    if method == "ping" and mode == "no-ping":
        raise Silent
    if method != "tools/call":
        return reply(message, {})
    case = params.get("arguments", {}).get("case", "echo")
    if case in CONTENT:
        extra = {"structuredContent": {"n": [1, None, "x"]}} if case == "two" else {}
        return reply(message, {"content": CONTENT[case], **extra})
    if case.startswith("error"):
        content = {"error": CONTENT["two"], "error-image": CONTENT["image"], "error-empty": []}[case]
        return reply(message, {"content": content, "isError": True, "structuredContent": {"dropped": True}})
    if case == "audio":
        return reply(message, {"content": [{"type": "audio", "data": PNG, "mimeType": "audio/wav"}]})
    if case == "blob-without-type":
        return reply(message, {"content": [{"type": "resource", "resource": {"uri": "file:///a", "blob": PNG}}]})
    if case == "rpc-error":
        return reply(message, error={"code": -32602, "message": "Unknown tool: zz"})
    if case == "die":
        os._exit(3)
    if case == "hang":
        raise Silent
    if case == "deep":
        deep: list = []
        for _ in range(500):
            deep = [deep]
        return reply(message, {"content": [], "structuredContent": {"a": deep}})
    if case == "wrong-shape":
        return reply(message, {"content": "text"})
    if case == "unknown-type":
        return reply(message, {"content": [{"type": "hologram"}]})
    if case == "huge":
        return reply(message, {"content": [{"type": "text", "text": "x" * (40 << 20)}]})
    if case == "large":
        return reply(message, {"content": [{"type": "text", "text": "y" * (3 << 20)}]})
    return reply(message, {"content": [{"type": "text", "text": json.dumps(params.get("arguments", {}))}]})


def before_reply(message: dict) -> list[str]:
    """Lines a noisy server puts ahead of a reply."""
    if (message.get("params") or {}).get("arguments", {}).get("case") != "noisy":
        return []
    return [
        "not json at all",
        "",
        "[1, 2]",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": "hi"}}),
        json.dumps({"jsonrpc": "2.0", "id": 999, "result": {"content": []}}),
        json.dumps({"jsonrpc": "2.0", "id": "p", "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": "s", "method": "sampling/createMessage", "params": {}}),
    ]


def stdio() -> None:
    if os.environ.get("MCP_FAKE_MODE") == "lingering":
        # A child of the server that keeps the pipes open and ignores a closed stdin.
        child = subprocess.Popen(["sleep", "60"])
        record({"method": "child", "params": {"child": child.pid}})
    for line in sys.stdin:
        message = json.loads(line)
        record(message)
        if "id" not in message or "method" not in message:
            continue
        for extra in before_reply(message):
            print(extra, flush=True)
        if os.environ.get("MCP_FAKE_MODE") == "deaf" and message["method"] == "tools/list":
            print(json.dumps(answer(message)), flush=True)
            time.sleep(60)
        try:
            print(json.dumps(answer(message)), flush=True)
            if (message.get("params") or {}).get("arguments", {}).get("case") == "last-words":
                if os.environ.get("MCP_FAKE_MODE") == "slow-exit":
                    time.sleep(0.5)
                os._exit(0)
        except Silent:
            pass
    if os.environ.get("MCP_FAKE_MODE") == "lingering":
        time.sleep(60)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def respond(self, status: int, body: bytes = b"", kind: str = "", headers: dict | None = None) -> None:
        self.send_response(status)
        if kind:
            self.send_header("Content-Type", kind)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def received(self, message: dict) -> None:
        kept = {k.lower(): v for k, v in self.headers.items() if k.lower().startswith(("mcp-", "authorization"))}
        record({"verb": self.command, "path": self.path, "headers": kept, **message})

    def do_GET(self) -> None:
        self.respond(405)

    def do_DELETE(self) -> None:
        self.received({})
        self.respond(200)

    def do_POST(self) -> None:
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.received(message)
        mode = os.environ.get("MCP_FAKE_MODE", "")
        if self.path == "/moved":
            return self.respond(307, headers={"Location": "/mcp"})
        if self.path == "/elsewhere":
            return self.respond(307, headers={"Location": os.environ["MCP_FAKE_ELSEWHERE"]})
        if self.path == "/loop":
            return self.respond(307, headers={"Location": "/loop"})
        if "id" not in message or "method" not in message:
            return self.respond(202)
        case = (message.get("params") or {}).get("arguments", {}).get("case")
        if case in ("500", "401"):
            return self.respond(int(case), b"secret detail", "text/plain")
        if case == "expired":
            return self.respond(404)
        if case == "html":
            return self.respond(200, b"<html></html>", "text/html")
        session = {"Mcp-Session-Id": "s-1"} if message["method"] == "initialize" and mode != "stateless" else {}
        try:
            body = answer(message)
        except Silent:
            time.sleep(10)
            return None
        except SystemExit:
            return None
        if mode != "sse":
            return self.respond(200, json.dumps(body).encode(), "application/json", session)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        for name, value in session.items():
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        for extra in before_reply(message):
            self.wfile.write(f"event: message\ndata: {extra}\n\n".encode())
        if case == "cut":
            return None
        if case == "stall":
            self.wfile.flush()
            time.sleep(10)
            return None
        self.wfile.write(f": comment\nevent: message\r\ndata: {json.dumps(body)}\r\n\r\n".encode())
        return None


def http() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    # The client gives up on some replies on purpose.
    server.handle_error = lambda *args: None
    print(server.server_address[1], flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sys.stdin.read()


if __name__ == "__main__":
    http() if "--http" in sys.argv else stdio()
