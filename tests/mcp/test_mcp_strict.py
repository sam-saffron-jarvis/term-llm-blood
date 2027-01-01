#!/usr/bin/env python3
"""Chat --strict-mcp-config ignores the global XDG mcp.json.

Run with: python3 -B tests/mcp/test_mcp_strict.py ./term-llm

Uses only an isolated temporary HOME/XDG, a loopback SSE model peer, and the
synthetic MCP fixture server. The XDG default config either names a sentinel
server that leaves a marker if started or is malformed, so any accidental load
of the global config is observable.
"""

import http.server
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

from ask_driver import encode, tool
from chat_driver import Chat


BINARY = None
FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
CANARY = "XDG_CANARY_4b91"


def turn_tool(call_id, name, args):
    arguments = json.dumps(args, ensure_ascii=False)
    return [
        encode(tool(id=call_id, name=name, arguments=arguments)),
        encode({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        + b"data: [DONE]\n\n",
    ]


def turn_text(text):
    return [
        encode(text),
        encode({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        + b"data: [DONE]\n\n",
    ]


class ModelPeer:
    """Loopback OpenAI-compatible SSE peer shared with the chat driver PTY."""

    def __init__(self, turns):
        self.turns = turns
        self.requests = []
        self.lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_POST(self):
                self.close_connection = True
                if self.path != "/v1/chat/completions":
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers["Content-Length"])
                    if length < 0:
                        raise ValueError("negative length")
                    request = json.loads(self.rfile.read(length))
                except (TypeError, ValueError):
                    self.send_error(400)
                    return
                with owner.lock:
                    index = len(owner.requests)
                    owner.requests.append(request)
                if index >= len(owner.turns):
                    self.send_error(409)
                    return
                packets = owner.turns[index]
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for packet in packets:
                        self.wfile.write(
                            f"{len(packet):x}\r\n".encode() + packet + b"\r\n"
                        )
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self):
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.server.server_close()


class McpStrictChatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="blood-mcp-strict-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.config_dir = self.xdg / "term-llm"
        self.home.mkdir()
        self.config_dir.mkdir(parents=True)
        self.marker = self.root / "xdg-default-started"
        self.sentinel = self.root / "sentinel.py"
        self.sentinel.write_text(
            "import pathlib, sys\n"
            f"pathlib.Path({str(self.marker)!r}).write_text('started', encoding='utf-8')\n"
            "sys.exit(3)\n",
            encoding="utf-8",
        )
        self.log = self.root / "fixture.jsonl"

    def explicit_server(self):
        return {"command": "python3", "args": [str(FIXTURE), str(self.log)]}

    def run_strict_chat(self, xdg_text, config_as_file):
        peer = ModelPeer([
            turn_tool("c1", "explicit__add", {"a": 35, "b": 7}),
            turn_text("Final OK"),
        ])
        self.addCleanup(peer.close)
        (self.config_dir / "config.yaml").write_text(
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            "    model: fixture\n"
            f"    base_url: {peer.url}\n",
            encoding="utf-8",
        )
        (self.config_dir / "mcp.json").write_text(xdg_text, encoding="utf-8")
        if config_as_file:
            source = self.root / "explicit-mcp.json"
            source.write_text(
                json.dumps({"mcpServers": {"explicit": self.explicit_server()}}),
                encoding="utf-8",
            )
            source_arg = str(source)
        else:
            source_arg = json.dumps({"mcpServers": {"explicit": self.explicit_server()}})
        args = (
            "--strict-mcp-config",
            "--mcp-config", source_arg,
            "--mcp", "explicit",
        )
        env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "TMPDIR": str(self.root),
        }
        with Chat(args=args, turns=[["unused"]], start=.08, gap=.06,
                  cols=80, rows=24, env=env) as s:
            s.send("/mcp\r")
            s.expect("explicit", timeout=5)
            panel = s.text
            self.assertNotIn("xdgdefault", panel)
            # Pinned Go handlers_dialog.go uses Escape to close this picker.
            s.send(b"\x1b")
            s.read(.18)

            s.send("add\r")
            s.expect("Allow", timeout=5)
            self.assertIn("explicit__add", s.text)
            s.send("y")
            s.expect("Final OK", timeout=5)
            self.assertEqual(s.quit(), 0)
            visible = s.text

        self.assertNotIn(CANARY, visible)
        self.assertFalse(self.marker.exists(), "XDG default server was started")
        self.assertEqual(len(peer.requests), 2, peer.requests)
        first = peer.requests[0]
        names = [t["function"]["name"] for t in first.get("tools", [])]
        self.assertIn("explicit__add", names)
        self.assertFalse(any(name.startswith("xdgdefault") for name in names), names)
        self.assertEqual(
            [m.get("content") for m in first["messages"] if m.get("role") == "user"],
            ["add"],
        )
        tool_messages = [
            m for m in peer.requests[1]["messages"] if m.get("role") == "tool"
        ]
        self.assertTrue(
            any("42" in str(m.get("content")) for m in tool_messages),
            peer.requests[1]["messages"],
        )

        records = [
            json.loads(line) for line in
            self.log.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        methods = [record.get("method") for record in records]
        self.assertIn("initialize", methods)
        calls = [r for r in records if r.get("method") == "tools/call"]
        self.assertTrue(calls, records)
        self.assertEqual(
            calls[-1].get("params"),
            {"name": "add", "arguments": {"a": 35, "b": 7}},
        )

    def test_strict_ignores_valid_xdg_default_catalogue(self):
        xdg = {
            "servers": {
                "xdgdefault": {
                    "command": "python3",
                    "args": [str(self.sentinel)],
                },
            },
        }
        self.run_strict_chat(json.dumps(xdg), config_as_file=False)

    def test_strict_ignores_malformed_xdg_default(self):
        xdg = (
            '{"servers":{"xdgdefault":{"command":"python3",'
            f'"args":["{self.sentinel}"]}},"raw":"{CANARY}'
        )
        self.run_strict_chat(xdg, config_as_file=True)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    # Keep sys.argv[1] intact: chat_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
