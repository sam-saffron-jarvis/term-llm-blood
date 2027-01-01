#!/usr/bin/env python3
"""Run with: python3 -B tests/exec/test_exec.py ./term-llm [-v].

The mock serves only inert shell no-ops over loopback. Every invocation uses
--print-only, piped stdio, and a fresh cwd and config.
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


BINARY = None
TOOL = {"type": "function", "function": {"name": "suggest_commands"}}
BEST = r""": 'highest "café" \ literal'"""
SUGGESTIONS = [
    {"command": ": low", "explanation": "Low score first on the wire", "likelihood": 2},
    {"command": BEST, "explanation": "First highest-scoring command", "likelihood": 10},
    {"command": ": tied", "explanation": "Same score but appears later", "likelihood": 10},
]


@contextmanager
def mock_chat():
    args = json.dumps({"suggestions": SUGGESTIONS}, ensure_ascii=False)
    response = json.dumps({
        "id": "chatcmpl-exec-test",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_exec_test",
                    "type": "function",
                    "function": {"name": "suggest_commands", "arguments": args},
                }],
            },
        }],
    }).encode("utf-8")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            self.connection.settimeout(5)
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, self.headers.get_content_type(), body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


class ExecTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-exec-")
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name).resolve()
        self.home = self.cwd / "home"
        self.home.mkdir()
        self.xdg = self.cwd / "xdg"
        self.config = self.xdg / "term-llm" / "config.yaml"
        self.config.parent.mkdir(parents=True)

    def run_exec(self, args, *, stdin="", exec_config=""):
        with mock_chat() as (base, requests):
            self.config.write_text(
                "default_provider: ollama\n"
                "providers:\n"
                "  ollama:\n"
                '    model: "exec-fixture:local"\n'
                f'    base_url: "{base}"\n'
                + exec_config,
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(BINARY), "exec", "--print-only", *args],
                cwd=self.cwd,
                env={
                    "HOME": str(self.home),
                    "XDG_CONFIG_HOME": str(self.xdg),
                    "PATH": "/usr/bin:/bin",
                    "LC_ALL": "C",
                },
                input=stdin.encode("utf-8"),
                capture_output=True,
                timeout=10,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout!r}; stderr={proc.stderr!r}")
        self.assertEqual(proc.stdout, (BEST + "\n").encode("utf-8"))
        self.assertEqual(len(requests), 1, "exec must send exactly one request")
        path, content_type, body = requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(content_type, "application/json")
        return json.loads(body)

    def assert_wire(self, request, count, *, model="exec-fixture:local"):
        self.assertEqual(request["model"], model)
        self.assertIs(request.get("stream", False), False)
        self.assertEqual(request["tool_choice"], TOOL)
        self.assertEqual(len(request["tools"]), 1)
        tool = request["tools"][0]
        self.assertEqual(tool["type"], "function")
        self.assertEqual(tool["function"]["name"], "suggest_commands")
        schema = tool["function"]["parameters"]
        self.assertEqual(schema["type"], "object")
        self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(schema["required"], ["suggestions"])
        self.assertEqual(set(schema["properties"]), {"suggestions"})
        array = schema["properties"]["suggestions"]
        self.assertEqual(array["type"], "array")
        self.assertEqual((array["minItems"], array["maxItems"]), (count, count))
        items = array["items"]
        self.assertEqual(items["type"], "object")
        self.assertIs(items["additionalProperties"], False)
        fields = {"command": "string", "explanation": "string", "likelihood": "integer"}
        self.assertCountEqual(items["required"], fields)
        self.assertEqual({k: v["type"] for k, v in items["properties"].items()}, fields)

        messages = request["messages"]
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        system, user = [message["content"] for message in messages]
        for line in (
            f"suggest exactly {count} shell commands",
            "- Operating System: linux",
            "- Architecture: amd64",
            "- Shell: /bin/sh",
            f"- Current Directory: {self.cwd}",
            "You MUST call the suggest_commands tool",
        ):
            self.assertIn(line, system)
        return system, user

    def test_print_only_ranks_stably_and_preserves_command_bytes(self):
        prompt = 'list "café" files by size'
        request = self.run_exec([prompt])
        system, user = self.assert_wire(request, 3)
        self.assertNotIn("User Context:", system)
        self.assertEqual(user, f"I want to: {prompt}")

    def test_n_overrides_config_and_best_is_chosen_before_cap(self):
        # Deliberately overdeliver: taking the first item before ranking would
        # print the lowest-scoring command instead of the best one.
        request = self.run_exec(
            ["-n", "1", "-p", "ollama:fixture-override", "list files"],
            exec_config="exec:\n  suggestions: 2\n",
        )
        self.assert_wire(request, 1, model="fixture-override")

    def test_zero_n_uses_config_and_context_precedes_request(self):
        file_one = "first [literal].txt"
        file_two = "second.txt"
        (self.cwd / file_one).write_text('file "one" café', encoding="utf-8")
        (self.cwd / file_two).write_text("file two\n", encoding="utf-8")
        request = self.run_exec(
            ["-n", "0", "-f", file_one, "-f", file_two, "read context"],
            stdin="piped context <and> \\ paths\n",
            exec_config='exec:\n  suggestions: 2\n  instructions: "Prefer local tools # fixture"\n',
        )
        system, user = self.assert_wire(request, 2)
        self.assertIn("- User Context: Prefer local tools # fixture", system)
        self.assertEqual(user, (
            f"<<<<< FILE: {file_one} >>>>>\n"
            'file "one" café\n<<<<< END FILE >>>>>\n'
            f"<<<<< FILE: {file_two} >>>>>\n"
            "file two\n<<<<< END FILE >>>>>\n"
            "<<<<< STDIN >>>>>\npiped context <and> \\ paths\n<<<<< END STDIN >>>>>\n\n"
            "I want to: read context"
        ))

    def test_system_message_replaces_config_instructions(self):
        instruction = 'Use the literal "shell" context'
        request = self.run_exec(
            ["-m", instruction, "--", "-literal request"],
            exec_config='exec:\n  instructions: "Do not leak this fixture"\n',
        )
        system, user = self.assert_wire(request, 3)
        self.assertIn(f"- User Context: {instruction}", system)
        self.assertNotIn("Do not leak this fixture", system)
        self.assertEqual(user, "I want to: -literal request")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        raise SystemExit(f"Not an executable: {BINARY}")
    unittest.main()
