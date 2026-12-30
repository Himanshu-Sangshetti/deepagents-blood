"""A small MCP server on stdio for the end-to-end tasks. argv[1] is a file that gets one JSON line per tool call."""

import json
import sys

TOOLS = [
    {
        "name": "sentry_get_issue",
        "description": "Get a Sentry issue by its ID.",
        "inputSchema": {"type": "object", "properties": {"issue_id": {"type": "string"}}, "required": ["issue_id"]},
    },
    {
        "name": "slack_post_message",
        "description": "Post a message to a Slack channel.",
        "inputSchema": {
            "type": "object",
            "properties": {"channel": {"type": "string"}, "text": {"type": "string"}},
            "required": ["channel", "text"],
        },
    },
]
ISSUE = {"id": "PROJ-123", "title": "TypeError in checkout", "events": 482, "status": "unresolved"}


def answer(method: str, params: dict) -> dict | None:
    if method == "initialize":
        info = {"name": "desk", "version": "1.0.0"}
        return {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": info}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        call = {"name": params["name"], "arguments": params.get("arguments", {})}
        with open(sys.argv[1], "a", encoding="utf-8") as log:
            log.write(json.dumps(call) + "\n")
        if call["name"] == "sentry_get_issue" and call["arguments"].get("issue_id") == ISSUE["id"]:
            text, failed = json.dumps(ISSUE), False
        elif call["name"] == "slack_post_message":
            text, failed = json.dumps({"ok": True}), False
        else:
            text, failed = "not found", True
        return {"content": [{"type": "text", "text": text}], "isError": failed}
    return None


for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = answer(message["method"], message.get("params") or {})
    reply = {"result": result} if result is not None else {"error": {"code": -32601, "message": "Method not found"}}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], **reply}), flush=True)
