"""The parts lookup as a tool server for Claude Code: MCP over standard input and output, one JSON message a line."""

from __future__ import annotations

import json
import os
import sys
from typing import TextIO

from cadsmith import __version__, catalog

PROTOCOL = "2025-06-18"
TOOLS = [
    {"name": "search",
     "description": "Find a bought part (board, servo, motor, sensor, connector, bearing, fastener) on step.parts. "
                    "Every word must match. Returns ids for measure.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "a model name, such as 'pi 5' or 'STS3032'"},
         "limit": {"type": "integer", "description": "most results to return, 10 by default"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "measure",
     "description": "Overall size, bodies, and holes and bosses with their positions, in millimetres, read off the "
                    "part's STEP file. The first time can take a minute.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": {"type": "string", "description": "a part id from search"}}},
     "annotations": {"readOnlyHint": True}},
]


def _call(name: str, arguments: dict) -> str:
    if name == "search":
        return catalog.describe_search(catalog.search(str(arguments.get("query", "")), arguments.get("limit") or 10))
    if name == "measure":
        return catalog.describe_measurement(catalog.measure(str(arguments.get("id", ""))))
    raise ValueError(f"no tool called {name!r}")


def answer(message: dict) -> dict | None:
    """The reply to one message, or None for a notification."""
    if "id" not in message:
        return None
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", PROTOCOL), "capabilities": {"tools": {}},
                  "serverInfo": {"name": "cadsmith-parts", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            text, failed = _call(params.get("name", ""), params.get("arguments") or {}), False
        except Exception as error:  # one bad part must not take the server down
            text, failed = str(error) or type(error).__name__, True
        result = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:
        return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def serve(source: TextIO, sink: TextIO) -> None:
    for line in source:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        reply = answer(message) if isinstance(message, dict) else None
        if reply is not None:
            sink.write(json.dumps(reply) + "\n")
            sink.flush()


def main() -> None:
    # The CAD kernel prints to standard output; send that to standard error and keep the real one for messages.
    sink = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    sys.stdin.reconfigure(encoding="utf-8")
    serve(sys.stdin, sink)
