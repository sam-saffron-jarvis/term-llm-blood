#!/usr/bin/env python3
"""An alias or effort suffix must not reach a model that allowed_models forbids."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

BINARY = Path(sys.argv.pop(1)).resolve()
MODELS = "[{id: real, alias: fast, reasoning_efforts: [low, high]}]"


class RewrittenModelTests(unittest.TestCase):
    def setUp(self):
        self.requests = requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                chunk = {"choices": [{"index": 0, "delta": {"content": "reply"}, "finish_reason": "stop"}]}
                data = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1"

    def ask(self, model, allowed):
        self.requests.clear()
        with tempfile.TemporaryDirectory(prefix="term-llm-policy-") as temp:
            home = Path(temp).resolve()
            config = home / "config/term-llm/config.yaml"
            config.parent.mkdir(parents=True)
            config.write_text(
                "default_provider: local\nproviders:\n  local:\n    type: openai_compatible\n"
                f"    base_url: {self.url}\n    api_key: fake\n    model: {model}\n"
                f"    models: {MODELS}\n    allowed_models: [{allowed}]\n")
            return subprocess.run(
                [str(BINARY), "ask", "--no-session", "hello"], cwd=home, stdin=subprocess.DEVNULL,
                env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
                     "XDG_DATA_HOME": str(home / "data"), "PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, timeout=20)

    def test_allowed_rewrites_are_sent(self):
        for model, allowed, wire in (("fast", "fast, real", "real"), ("other-high", "other-high, other", "other")):
            with self.subTest(model):
                result = self.ask(model, allowed)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([r["model"] for r in self.requests], [wire])

    def test_forbidden_rewrites_send_nothing(self):
        for model in ("fast", "other-high"):
            with self.subTest(model):
                result = self.ask(model, model)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
