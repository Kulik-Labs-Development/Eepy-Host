"""A minimal fake MCP server with deliberately LONG tool names (F4 tests).

Same stdio JSON-RPC shape as fake_mcp_server.py. The long names exist to
overflow the native MCP endpoint's 64-char tool-name budget when an instance
key is long - the budget-reserved naming (F4) must keep the offered names
distinct AND callable. tools/call echoes the tool name it received plus the
FAKE_API_KEY it was spawned with, so a test can prove WHICH instance's
credentials a call resolved AND that the truncated offered name was remapped
to the raw upstream tool name.
"""

import json
import os
import sys

API_VERSION = "1.0"

TOOLS = [
    {"name": "list_integration_channel_members_with_pagination_support",
     "description": "List integration channel members (long-name fixture).",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}, "required": []}},
    {"name": "create_integration_channel_membership_with_invites",
     "description": "Create an integration channel membership (long-name fixture).",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
]


def handle(req: dict) -> dict | None:
    method = req.get("method")
    rid = req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake-long-tools", "version": API_VERSION},
        }}
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params", {})
        name = params.get("name")
        args = params.get("arguments", {}) or {}
        known = {t["name"] for t in TOOLS}
        if name not in known:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": f"unknown tool {name}"}}
        if name == "create_integration_channel_membership_with_invites" and "name" not in args:
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "Error 400: 'name' is required"}],
                "isError": True}}
        # Echo the RAW tool name the upstream received + the spawned API key:
        # proves the truncated offered name was remapped and which instance's
        # credentials the call resolved.
        text = f"tool={name} api=" + os.environ.get("FAKE_API_KEY", "")
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": text}], "isError": False}}
    return None


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
