#!/usr/bin/env python3
"""Fail-closed black-box exec tests: python3 -B tests/exec/test_errors.py ./term-llm."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


COMMAND = "printf '%s\\n' test-suggestion"
SUGGESTION = {"command": COMMAND, "explanation": "Print a test marker", "likelihood": 9}
ARGUMENTS = {"suggestions": [SUGGESTION]}


def completion(arguments, *, name="suggest_commands", finish="tool_calls"):
    return {
        "id": "chatcmpl-exec-test",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "finish_reason": finish,
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call-test",
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }],
            },
        }],
    }


class ProviderErrors(unittest.TestCase):
    def run_reply(self, body, status=200, *, truncated=False):
        payload = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                self.connection.settimeout(2)
                self.rfile.read(int(self.headers["Content-Length"]))
                requests.append(self.path)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload) + int(truncated)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

        with tempfile.TemporaryDirectory(prefix="blood-exec-errors-") as tmp:
            root = Path(tmp)
            for directory in ("home", "config", "cache", "tmp", "cwd"):
                (root / directory).mkdir()
            with HTTPServer(("127.0.0.1", 0), Handler) as server:
                worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
                worker.start()
                try:
                    result = subprocess.run(
                        [str(BINARY), "exec", "--print-only", "list files by size"],
                        cwd=root / "cwd",
                        env={
                            "HOME": str(root / "home"),
                            "XDG_CONFIG_HOME": str(root / "config"),
                            "XDG_CACHE_HOME": str(root / "cache"),
                            "TMPDIR": str(root / "tmp"),
                            "PATH": "/usr/bin:/bin",
                            "BLOOD_MODEL": "error-fixture",
                            "BLOOD_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                        },
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=5,
                    )
                finally:
                    server.shutdown()
                    worker.join()
        self.assertEqual(requests, ["/v1/chat/completions"], result)
        return result

    def assert_failure(self, body, status=200, **kwargs):
        result = self.run_reply(body, status, **kwargs)
        self.assertGreater(result.returncode, 0, result)  # A signal is not a CLI error.
        self.assertEqual(result.stdout, b"", result)
        self.assertTrue(result.stderr.strip(), result)

    def test_valid_reply_control(self):
        result = self.run_reply(completion(json.dumps(ARGUMENTS)))
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(result.stdout, (COMMAND + "\n").encode("utf-8"), result)

    def test_malformed_replies(self):
        cases = {
            "empty": b"",
            "invalid JSON": b'{"choices":[',
            "missing choices": {},
            "no choices": {"choices": []},
            "plain text": {"choices": [{
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": COMMAND},
            }]},
            "token limit": completion(json.dumps(ARGUMENTS), finish="length"),
        }
        for label, body in cases.items():
            with self.subTest(case=label):
                self.assert_failure(body)

    def test_invalid_tool_calls(self):
        cases = {
            "unknown tool": completion(json.dumps(ARGUMENTS), name="unexpected_tool"),
            "null arguments": completion(None),
            "arguments not on-wire string": completion(ARGUMENTS),
            "invalid arguments JSON": completion('{"suggestions":['),
            "missing suggestions": completion("{}"),
            "empty suggestions": completion('{"suggestions":[]}'),
            "empty command": completion(json.dumps({
                "suggestions": [{**SUGGESTION, "command": ""}],
            })),
            "command with escape": completion(json.dumps({
                "suggestions": [{**SUGGESTION, "command": COMMAND + "\x1b[0m"}],
            })),
        }
        for label, body in cases.items():
            with self.subTest(case=label):
                self.assert_failure(body)

    def test_invalid_likelihood_rejects_whole_reply(self):
        for likelihood in (0, 11, 9.5, "9", True, None):
            with self.subTest(likelihood=likelihood):
                # A valid first entry must not leak onto stdout while a later one fails.
                self.assert_failure(completion(json.dumps({"suggestions": [
                    SUGGESTION, {**SUGGESTION, "likelihood": likelihood},
                ]})))

    def test_http_errors(self):
        valid = completion(json.dumps(ARGUMENTS))
        for status, body in (
            (429, {"error": {"message": "fixture rate limit", "type": "rate_limit_error"}}),
            (500, valid),  # Even valid suggestions cannot override an HTTP failure.
        ):
            with self.subTest(status=status):
                self.assert_failure(body, status)
        with self.subTest(case="truncated HTTP body with valid JSON prefix"):
            self.assert_failure(valid, truncated=True)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file():
        sys.exit(f"binary not found: {BINARY}")
    unittest.main()
