#!/usr/bin/env python3
"""Hermetic streamable-HTTP MCP test: python3 -B tests/mcp/test_mcp_http.py ./term-llm.

Runs `mcp run` against an ephemeral loopback JSON-RPC server. The server
issues a session id on initialize and rejects any later request that omits or
changes it, so the tool call can succeed only if session continuity holds.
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
SESSION = "synthetic-session-6c1f0a"
HEADER_VALUE = "synthetic-header-value-91b2"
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


class SyntheticMcpHttp:
    """Loopback streamable HTTP MCP server using plain JSON responses."""

    def __init__(self):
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

            def _record(self, http_method, headers, body=b""):
                entry = {
                    "http_method": http_method,
                    "path": self.path,
                    "headers": headers,
                    "body": body,
                    "method": None,
                    "id": None,
                    "params": None,
                }
                with owner.lock:
                    owner.requests.append(entry)
                return entry

            def _send(self, status, payload=None, extra_headers=None):
                body = b""
                if payload is not None:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers = {
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                    "Connection": "close",
                }
                if extra_headers:
                    headers.update(extra_headers)
                try:
                    self.send_response(status)
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    if body:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _json_rpc(self, msg, headers, entry):
                method = msg.get("method")
                msg_id = msg.get("id")
                params = msg.get("params")
                entry["method"] = method
                entry["id"] = msg_id
                entry["params"] = params
                if not isinstance(method, str):
                    with owner.lock:
                        owner.errors.append(f"invalid JSON-RPC method: {msg!r}")
                    self._send(
                        400,
                        {"jsonrpc": "2.0", "id": msg_id,
                         "error": {"code": -32600, "message": "Invalid Request"}},
                    )
                    return
                session = headers.get("mcp-session-id")
                extra = None
                if method == "initialize":
                    with owner.lock:
                        owner.issued = True
                    extra = {"Mcp-Session-Id": SESSION}
                elif session != SESSION:
                    with owner.lock:
                        owner.violations.append(
                            f"{method}: expected session {SESSION!r}, got {session!r}"
                        )
                    self._send(
                        400,
                        {"jsonrpc": "2.0", "id": msg_id,
                         "error": {"code": -32000, "message": "Bad session"}},
                    )
                    return

                if msg_id is None:
                    # notifications/initialized and other notifications.
                    self._send(202, None, extra)
                    return

                if method == "initialize":
                    requested = params.get("protocolVersion") if isinstance(params, dict) else None
                    result = {
                        "protocolVersion": requested or "2025-03-26",
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "synthetic-http", "version": "1.0"},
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
                        if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                   for v in (a, b)):
                            result = {
                                "isError": True,
                                "content": [{"type": "text", "text": "a and b must be numbers"}],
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
                        result = {"isError": False, "content": [{"type": "text", "text": text}]}
                    else:
                        self._send(
                            200,
                            {"jsonrpc": "2.0", "id": msg_id,
                             "error": {"code": -32602, "message": "Unknown tool"}},
                            extra,
                        )
                        return
                else:
                    self._send(
                        200,
                        {"jsonrpc": "2.0", "id": msg_id,
                         "error": {"code": -32601, "message": "Method not found"}},
                        extra,
                    )
                    return
                self._send(200, {"jsonrpc": "2.0", "id": msg_id, "result": result}, extra)

            def do_POST(self):
                self.connection.settimeout(4)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(length) if length > 0 else b""
                except (TypeError, ValueError):
                    with owner.lock:
                        owner.errors.append("bad Content-Length")
                    self._send(400, {"error": "bad request"})
                    return
                headers = self._headers()
                entry = self._record("POST", headers, body)
                try:
                    msg = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    with owner.lock:
                        owner.errors.append(f"invalid JSON body: {body!r}")
                    self._send(400, {"error": "invalid json"})
                    return
                if not isinstance(msg, dict):
                    with owner.lock:
                        owner.errors.append(f"non-object JSON-RPC body: {msg!r}")
                    self._send(400, {"error": "invalid request"})
                    return
                self._json_rpc(msg, headers, entry)

            def do_GET(self):
                self._record("GET", self._headers())
                self._send(405, {"error": "GET not supported"})

            def do_DELETE(self):
                headers = self._headers()
                self._record("DELETE", headers)
                if headers.get("mcp-session-id") != SESSION:
                    with owner.lock:
                        owner.violations.append("DELETE without session id")
                self._send(204, None)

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


class McpHttpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-mcp-http-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()
        self.server = SyntheticMcpHttp()
        self.addCleanup(self.server.close)
        config_dir = self.xdg / "term-llm"
        config_dir.mkdir(parents=True)
        (config_dir / "mcp.json").write_text(
            json.dumps({
                "servers": {
                    "demo": {
                        "type": "http",
                        "url": self.server.url,
                        "headers": {"X-Synthetic": HEADER_VALUE},
                    }
                }
            }),
            encoding="utf-8",
        )
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
            "LC_ALL": "C.UTF-8",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }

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

    def test_mcp_run_http_json_session_continuity(self):
        result = self.cli("mcp", "run", "demo", "add", "a=35", "b=7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "42\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.server.errors, [])
        self.assertEqual(self.server.violations, [])
        self.assertTrue(self.server.issued)

        posts = [r for r in self.server.requests if r["http_method"] == "POST"]
        self.assertTrue(posts, self.server.requests)
        self.assertEqual(posts[0]["method"], "initialize")
        self.assertIsNotNone(posts[0]["id"])
        methods = [r["method"] for r in posts]
        self.assertEqual(methods.count("initialize"), 1)
        self.assertIn("notifications/initialized", methods)
        self.assertIn("tools/list", methods)
        self.assertIn("tools/call", methods)

        for request in posts:
            headers = request["headers"]
            self.assertEqual(headers.get("x-synthetic"), HEADER_VALUE, request)
            self.assertIn("application/json", headers.get("content-type", "").lower())
            if request["method"] != "initialize":
                self.assertEqual(headers.get("mcp-session-id"), SESSION, request)

        calls = [r for r in posts if r["method"] == "tools/call"]
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["params"]["name"], "add")
        arguments = calls[0]["params"]["arguments"]
        self.assertEqual(arguments, {"a": 35, "b": 7})
        self.assertIsInstance(arguments["a"], (int, float))
        self.assertIsInstance(arguments["b"], (int, float))

        for secret in (SESSION, HEADER_VALUE):
            self.assertNotIn(secret, result.stdout)
            self.assertNotIn(secret, result.stderr)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
