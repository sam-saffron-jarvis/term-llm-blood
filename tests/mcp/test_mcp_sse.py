#!/usr/bin/env python3
"""Hermetic MCP streamable-HTTP SSE test: python3 -B tests/mcp/test_mcp_sse.py ./term-llm.

Runs `mcp run` against an ephemeral loopback HTTP MCP server that answers with
text/event-stream bodies containing a server notification before the matching
JSON-RPC reply. No live services or user configuration are used.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


BINARY = None
SESSION = "synthetic-sse-session-5a90"
NOTIFICATION_TEXT = "synthetic progress before reply"
NOTIFICATION = {
    "jsonrpc": "2.0",
    "method": "notifications/message",
    "params": {"level": "info", "data": NOTIFICATION_TEXT},
}
TOOLS = [
    {
        "name": "add",
        "description": "Add two numbers",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
            "required": ["a", "b"],
        },
    },
    {
        "name": "echo",
        "description": "Return a value",
        "inputSchema": {
            "type": "object",
            "properties": {"value": {}},
            "required": ["value"],
        },
    },
]


class SyntheticSseMcp:
    """Loopback streamable-HTTP MCP server emitting SSE with a leading notification."""

    def __init__(self, sse_methods, framed=False):
        self.sse_methods = set(sse_methods)
        self.framed = framed
        self.lock = threading.Lock()
        self.requests = []
        self.errors = []
        self.violations = []
        self.issued = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _headers(self):
                return {key.lower(): value for key, value in self.headers.items()}

            def _send(self, status, body=b"", content_type=None, extra_headers=None):
                headers = {
                    "Content-Length": str(len(body)),
                    "Connection": "close",
                }
                if content_type:
                    headers["Content-Type"] = content_type
                if extra_headers:
                    headers.update(extra_headers)
                self.close_connection = True
                try:
                    self.send_response(status)
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    if body:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _json(self, status, payload, extra_headers=None):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send(status, body, "application/json", extra_headers)

            @staticmethod
            def _sse_event(payload):
                encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                return f"event: message\ndata: {encoded}\n\n"

            def _send_sse(self, entry, msg_id, result, extra_headers):
                reply = {"jsonrpc": "2.0", "id": msg_id, "result": result}
                if owner.framed:
                    # A comment, an empty priming event, then the notification
                    # and the matching reply.
                    body = ": keep-alive\n\n"
                    body += "event: message\ndata:\n\n"
                    body += self._sse_event(NOTIFICATION)
                    body += self._sse_event(reply)
                else:
                    body = self._sse_event(NOTIFICATION) + self._sse_event(reply)
                entry["reply"] = "sse"
                self._send(
                    200, body.encode("utf-8"), "text/event-stream", extra_headers
                )

            def _rpc(self, msg, headers, entry):
                method = msg.get("method")
                msg_id = msg.get("id")
                params = msg.get("params")
                entry["method"] = method
                entry["id"] = msg_id
                entry["params"] = params
                if not isinstance(method, str):
                    with owner.lock:
                        owner.errors.append(f"invalid JSON-RPC method: {msg!r}")
                    self._json(
                        400,
                        {"jsonrpc": "2.0", "id": msg_id,
                         "error": {"code": -32600, "message": "Invalid Request"}},
                    )
                    return

                extra = None
                if method == "initialize":
                    with owner.lock:
                        owner.issued = True
                    extra = {"Mcp-Session-Id": SESSION}
                elif headers.get("mcp-session-id") != SESSION:
                    with owner.lock:
                        owner.violations.append(
                            f"{method}: expected session {SESSION!r}, "
                            f"got {headers.get('mcp-session-id')!r}"
                        )
                    self._json(
                        400,
                        {"jsonrpc": "2.0", "id": msg_id,
                         "error": {"code": -32000, "message": "Bad session"}},
                    )
                    return

                if msg_id is None:
                    entry["reply"] = "accepted"
                    self._send(202, b"", extra_headers=extra)
                    return

                if method == "initialize":
                    requested = (
                        params.get("protocolVersion") if isinstance(params, dict) else None
                    )
                    result = {
                        "protocolVersion": requested or "2025-03-26",
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "synthetic-sse", "version": "1.0"},
                    }
                elif method == "ping":
                    result = {}
                elif method == "tools/list":
                    result = {"tools": TOOLS}
                elif method == "tools/call":
                    params = params if isinstance(params, dict) else {}
                    name = params.get("name")
                    arguments = params.get("arguments")
                    arguments = arguments if isinstance(arguments, dict) else {}
                    if name == "add":
                        a, b = arguments.get("a"), arguments.get("b")
                        if not all(
                            isinstance(v, (int, float)) and not isinstance(v, bool)
                            for v in (a, b)
                        ):
                            result = {
                                "isError": True,
                                "content": [{"type": "text",
                                             "text": "a and b must be numbers"}],
                            }
                        else:
                            result = {
                                "isError": False,
                                "content": [{"type": "text", "text": str(a + b)}],
                            }
                    elif name == "echo":
                        value = arguments.get("value")
                        if isinstance(value, str):
                            text = value
                        else:
                            text = json.dumps(value, ensure_ascii=False)
                        result = {
                            "isError": False,
                            "content": [{"type": "text", "text": text}],
                        }
                    else:
                        entry["reply"] = "json"
                        self._json(
                            200,
                            {"jsonrpc": "2.0", "id": msg_id,
                             "error": {"code": -32602, "message": "Unknown tool"}},
                            extra,
                        )
                        return
                else:
                    entry["reply"] = "json"
                    self._json(
                        200,
                        {"jsonrpc": "2.0", "id": msg_id,
                         "error": {"code": -32601, "message": "Method not found"}},
                        extra,
                    )
                    return

                if method in owner.sse_methods:
                    self._send_sse(entry, msg_id, result, extra)
                else:
                    entry["reply"] = "json"
                    self._json(
                        200,
                        {"jsonrpc": "2.0", "id": msg_id, "result": result},
                        extra,
                    )

            def do_POST(self):
                self.connection.settimeout(4)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(length) if length > 0 else b""
                except (TypeError, ValueError):
                    with owner.lock:
                        owner.errors.append("bad Content-Length")
                    self._json(400, {"error": "bad request"})
                    return
                headers = self._headers()
                entry = {
                    "http_method": "POST",
                    "path": self.path,
                    "headers": headers,
                    "body": body,
                    "method": None,
                    "id": None,
                    "params": None,
                    "reply": None,
                }
                with owner.lock:
                    owner.requests.append(entry)
                try:
                    msg = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    with owner.lock:
                        owner.errors.append(f"invalid JSON body: {body!r}")
                    self._json(400, {"error": "invalid json"})
                    return
                if not isinstance(msg, dict):
                    with owner.lock:
                        owner.errors.append(f"non-object JSON-RPC body: {msg!r}")
                    self._json(400, {"error": "invalid request"})
                    return
                self._rpc(msg, headers, entry)

            def do_GET(self):
                with owner.lock:
                    owner.requests.append(
                        {"http_method": "GET", "path": self.path,
                         "headers": self._headers(), "body": b"",
                         "method": None, "id": None, "params": None, "reply": None}
                    )
                self._json(405, {"error": "GET not supported"})

            def do_DELETE(self):
                with owner.lock:
                    owner.requests.append(
                        {"http_method": "DELETE", "path": self.path,
                         "headers": self._headers(), "body": b"",
                         "method": None, "id": None, "params": None, "reply": None}
                    )
                self._send(204, b"")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class McpSseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-mcp-sse-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
            "LC_ALL": "C.UTF-8",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }

    def configure(self, sse_methods, framed=False):
        server = SyntheticSseMcp(sse_methods, framed=framed)
        self.addCleanup(server.close)
        config_dir = self.xdg / "term-llm"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "mcp.json").write_text(
            json.dumps({
                "servers": {
                    "demo": {
                        "type": "http",
                        "url": server.url,
                    }
                }
            }),
            encoding="utf-8",
        )
        return server

    def cli(self, *args):
        return subprocess.run(
            [str(BINARY), *args],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=8,
        )

    def assert_wire(self, server, expected_methods):
        self.assertEqual(server.errors, [])
        self.assertEqual(server.violations, [])
        self.assertTrue(server.issued)
        posts = [r for r in server.requests if r["http_method"] == "POST"]
        self.assertTrue(posts, server.requests)
        self.assertEqual(posts[0]["method"], "initialize")
        methods = [r["method"] for r in posts]
        self.assertEqual(methods.count("initialize"), 1)
        self.assertEqual(methods.count("tools/call"), 1)
        for method in expected_methods:
            self.assertIn(method, methods, posts)
        for request in posts:
            headers = request["headers"]
            self.assertIn(
                "application/json", headers.get("content-type", "").lower(), request
            )
            if request["method"] != "initialize":
                self.assertEqual(headers.get("mcp-session-id"), SESSION, request)
        return posts

    def test_sse_tool_call_notification_before_reply(self):
        server = self.configure({"tools/call"})
        result = self.cli("mcp", "run", "demo", "add", "a=35", "b=7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "42\n")
        self.assertEqual(result.stderr, "")

        posts = self.assert_wire(
            server, ("initialize", "notifications/initialized",
                     "tools/list", "tools/call")
        )
        calls = [r for r in posts if r["method"] == "tools/call"]
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["reply"], "sse", calls[0])
        self.assertEqual(calls[0]["params"]["name"], "add")
        arguments = calls[0]["params"]["arguments"]
        self.assertEqual(arguments, {"a": 35, "b": 7})
        for key in ("a", "b"):
            self.assertIsInstance(arguments[key], (int, float))
        self.assertNotIn(NOTIFICATION_TEXT, result.stdout)
        self.assertNotIn(NOTIFICATION_TEXT, result.stderr)

    def test_all_sse_responses_skip_notification_and_priming_event(self):
        server = self.configure(
            {"initialize", "tools/list", "tools/call"}, framed=True
        )
        result = self.cli("mcp", "run", "demo", "echo", "value=hello")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "hello\n")
        self.assertEqual(result.stderr, "")

        posts = self.assert_wire(
            server, ("initialize", "notifications/initialized",
                     "tools/list", "tools/call")
        )
        for request in posts:
            if request["method"] in {"initialize", "tools/list", "tools/call"}:
                self.assertEqual(request["reply"], "sse", request)
        calls = [r for r in posts if r["method"] == "tools/call"]
        self.assertEqual(calls[0]["params"]["arguments"], {"value": "hello"})
        self.assertNotIn(NOTIFICATION_TEXT, result.stdout)
        self.assertNotIn(NOTIFICATION_TEXT, result.stderr)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
