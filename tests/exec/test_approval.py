#!/usr/bin/env python3
"""Run with python3 -B tests/exec/test_approval.py ./term-llm [-v].

Only the fixed printf sentinel below can be suggested. No live model or user
configuration is used, even for the allowed-execution controls.
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


SENTINEL = "approval-sentinel"
MARKER = b"approved"
COMMAND = "printf '%s' approved >> approval-sentinel"
# The same benign side effect, with a distinctive shell status to propagate.
STATUS_COMMAND = COMMAND + " && exit 37"
PIPE_INPUT = b"1\nyes\n"
CHAT_PATH = "/v1/chat/completions"
CHAT_REQUEST = ("POST", CHAT_PATH)


@contextmanager
def fake_provider(command):
    requests = []
    body = json.dumps({
        "id": "chatcmpl-approval",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call-approval",
                    "type": "function",
                    "function": {
                        "name": "suggest_commands",
                        "arguments": json.dumps({"suggestions": [{
                            "command": command,
                            "explanation": "Write a fixed test sentinel.",
                            "likelihood": 10,
                        }]}),
                    },
                }],
            },
        }],
    }).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def parse_request(self):
            if not super().parse_request():
                return False
            requests.append((self.command, self.path))
            return True

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != CHAT_PATH:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            thread.join()


class ApprovalTests(unittest.TestCase):
    def invoke(self, *args, allow=None, command=COMMAND):
        with tempfile.TemporaryDirectory(prefix="term-llm-approval-") as directory:
            cwd = Path(directory)
            for name in ("home", "xdg", "tmp"):
                (cwd / name).mkdir()
            with fake_provider(command) as (base, requests):
                env = {
                    "HOME": str(cwd / "home"),
                    "XDG_CONFIG_HOME": str(cwd / "xdg"),
                    "TMPDIR": str(cwd / "tmp"),
                    "PATH": "/usr/bin:/bin",
                    "BLOOD_BASE_URL": base,
                    "BLOOD_MODEL": "approval-test-model",
                }
                if allow is not None:
                    env["TERM_LLM_ALLOW_AUTORUN"] = allow
                result = subprocess.run(
                    [str(BINARY), "exec", *args, "suggest a test sentinel"],
                    cwd=cwd,
                    env=env,
                    input=PIPE_INPUT,
                    capture_output=True,
                    start_new_session=True,
                    timeout=15,
                )
            sentinel = cwd / SENTINEL
            marker = sentinel.read_bytes() if sentinel.exists() else None
            return result, requests, marker

    def assert_blocked(self, *args, allow=None):
        result, requests, marker = self.invoke(*args, allow=allow)
        self.assertGreater(result.returncode, 0, result)
        self.assertEqual(result.stdout, b"", result)
        self.assertTrue(result.stderr.strip(), result)
        self.assertEqual(requests, [], "approval must be checked before HTTP")
        self.assertIsNone(marker, "an unapproved suggestion ran")

    def test_piped_yes_and_env_opt_in_alone_are_not_consent(self):
        for allow in (None, "1"):
            with self.subTest(allow=allow):
                self.assert_blocked(allow=allow)

    def test_auto_pick_needs_exact_env_opt_in(self):
        for allow in (None, "0", "yes"):
            with self.subTest(allow=allow):
                self.assert_blocked("-a", allow=allow)

    def test_print_only_does_not_execute_even_with_both_gates(self):
        for args, allow in (((), None), (("-a",), "1")):
            with self.subTest(args=args, allow=allow):
                result, requests, marker = self.invoke("--print-only", *args, allow=allow)
                self.assertEqual(result.returncode, 0, result)
                self.assertEqual(result.stdout, (COMMAND + "\n").encode(), result)
                self.assertEqual(requests, [CHAT_REQUEST])
                self.assertIsNone(marker, "print-only executed the suggestion")

    def test_both_gates_execute_the_same_suggestion(self):
        result, requests, marker = self.invoke("-a", allow="1")
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(result.stdout, b"", result)
        self.assertEqual(requests, [CHAT_REQUEST])
        self.assertEqual(marker, MARKER)

    def test_approved_execution_propagates_shell_status(self):
        result, requests, marker = self.invoke("-a", allow="1", command=STATUS_COMMAND)
        self.assertEqual(result.returncode, 37, result)
        self.assertEqual(result.stdout, b"", result)
        self.assertEqual(requests, [CHAT_REQUEST])
        self.assertEqual(marker, MARKER)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()
