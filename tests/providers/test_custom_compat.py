#!/usr/bin/env python3
"""OpenAI-compatible custom provider and vLLM direct wire tests.

Usage: python3 -B /path/to/test_custom_compat.py /absolute/path/to/term-llm

Only a temporary HOME/XDG tree, an explicit temporary Go YAML config, fake
credentials, local fixture files and one loopback ThreadingHTTPServer are used.
"""

import http.server
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path


BINARY = None

LAB_ROOT_PATH = "/team/lab/v1"
VLLM_ROOT_PATH = "/cluster/vllm/v1"
LAB_PATH = LAB_ROOT_PATH + "/chat/completions"
VLLM_PATH = VLLM_ROOT_PATH + "/chat/completions"
LAB_KEY = "fixture-lab-key"
VLLM_KEY = "fixture-vllm-key"
LAB_MODEL = "lab-model"
VLLM_MODEL = "vllm-model"
DONE = b"data: [DONE]\n\n"


def sse(payload):
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return b"data: " + data.encode("utf-8") + b"\n\n"


def delta(content=None, tool_calls=None):
    payload = {}
    if content is not None:
        payload["content"] = content
    if tool_calls is not None:
        payload["tool_calls"] = tool_calls
    return sse({"choices": [{"index": 0, "delta": payload, "finish_reason": None}]})


def finish(reason):
    return sse({"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]})


class CompatFixture:
    """Loopback SSE server plus a temp config defining lab and vllm."""

    def __init__(self, provider, turns, files=None):
        if provider == "lab":
            self.path = LAB_PATH
        elif provider == "vllm":
            self.path = VLLM_PATH
        else:
            raise ValueError(f"unknown provider: {provider}")
        self.provider = provider
        self.turns = turns
        self.files = files or {}
        self.requests = []
        self.errors = []
        self.served = 0
        self._lock = threading.Lock()

    def __enter__(self):
        if BINARY is None:
            raise RuntimeError("binary path unavailable")
        self.binary = BINARY
        self._tmp = tempfile.TemporaryDirectory(prefix="compat-")
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.work = self.root / "work"
        self.home.mkdir()
        (self.xdg / "term-llm").mkdir(parents=True)
        self.work.mkdir()
        for name, content in self.files.items():
            target = (self.work / name).resolve()
            if not target.is_relative_to(self.work):
                raise ValueError("fixture file escapes work directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _record(self, method):
                raw_length = self.headers.get("Content-Length")
                try:
                    length = int(raw_length) if raw_length is not None else 0
                except ValueError:
                    length = -1
                if length < 0 or length > 8 * 1024 * 1024:
                    raw = b""
                else:
                    raw = self.rfile.read(length) if length else b""
                entry = {
                    "method": method,
                    "path": self.path,
                    "headers": {
                        key.lower(): value for key, value in self.headers.items()
                    },
                    "body": raw,
                }
                with owner._lock:
                    owner.requests.append(entry)
                return entry

            def _reject(self, status):
                self.close_connection = True
                try:
                    self.send_error(status)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _handle(self, method):
                entry = self._record(method)
                if method != "POST":
                    with owner._lock:
                        owner.errors.append(f"unexpected {method} {entry['path']}")
                    self._reject(405)
                    return
                if entry["path"] != owner.path:
                    with owner._lock:
                        owner.errors.append(f"unexpected request path {entry['path']!r}")
                    self._reject(404)
                    return
                with owner._lock:
                    index = owner.served
                    if index < len(owner.turns):
                        owner.served += 1
                    else:
                        index = None
                        owner.errors.append("unexpected extra provider request")
                if index is None:
                    self._reject(500)
                    return
                packets = owner.turns[index]
                payload = b"".join(packets)
                self.close_connection = True
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for packet in packets:
                        self.wfile.write(packet)
                        self.wfile.flush()
                        time.sleep(0.01)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_POST(self):
                self._handle("POST")

            def do_GET(self):
                self._handle("GET")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self.server.serve_forever, args=(0.02,), daemon=True
        )
        self._thread.start()

        port = self.server.server_port
        self.config = self.root / "config.yaml"
        self.config.write_text(
            "default_provider: lab\n"
            "providers:\n"
            "  lab:\n"
            "    type: openai_compatible\n"
            f"    base_url: http://127.0.0.1:{port}{LAB_ROOT_PATH}\n"
            f"    api_key: {LAB_KEY}\n"
            f"    model: {LAB_MODEL}\n"
            "  vllm:\n"
            "    type: vllm\n"
            f"    base_url: http://127.0.0.1:{port}{VLLM_ROOT_PATH}\n"
            f"    api_key: {VLLM_KEY}\n"
            f"    model: {VLLM_MODEL}\n",
            encoding="utf-8",
        )
        self.config.chmod(0o600)
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        return self

    def __exit__(self, exc_type, *_):
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)
        self._tmp.cleanup()
        if exc_type is None and self.errors:
            raise AssertionError("; ".join(self.errors))
        return False

    def run(self, args, timeout=15):
        return subprocess.run(
            [str(self.binary), "--config", str(self.config), *args],
            cwd=str(self.work),
            env=dict(self.env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )


class CompatWireTests(unittest.TestCase):
    def check_request(self, request, path, key, model):
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], path)
        self.assertEqual(request["headers"].get("authorization"), f"Bearer {key}")
        self.assertIn(
            "application/json", request["headers"].get("content-type", "")
        )
        body = json.loads(request["body"].decode("utf-8"))
        self.assertIsInstance(body, dict)
        self.assertEqual(body.get("model"), model)
        self.assertIs(body.get("stream"), True)
        self.assertEqual(body.get("stream_options"), {"include_usage": True})
        if body.get("tools"):
            self.assertIs(body.get("parallel_tool_calls"), True)
            self.assertEqual(body.get("tool_choice"), "auto")
        else:
            self.assertNotIn("parallel_tool_calls", body)
            self.assertNotIn("tool_choice", body)
        return body

    def check_hygiene(self, result, fixture, *requests):
        diagnostics = result.stdout + result.stderr
        bodies = [r["body"].decode("utf-8", "replace") for r in requests]
        for secret in (LAB_KEY, VLLM_KEY, str(fixture.config)):
            self.assertNotIn(secret.encode("utf-8"), diagnostics)
            for body in bodies:
                self.assertNotIn(secret, body)

    def check_text_stream(self, provider, model, path, key):
        prompt = f"Say hello through the {provider} gateway."
        expected = f"{provider} streams cleanly."
        turn = [
            delta(content=f"{provider} "),
            delta(content="streams "),
            delta(content="cleanly."),
            finish("stop"),
            DONE,
        ]
        with CompatFixture(provider, [turn]) as fx:
            result = fx.run(
                [
                    "ask",
                    "--no-session",
                    "--text",
                    "--porcelain",
                    "--no-spinner",
                    "-p",
                    f"{provider}:{model}",
                    prompt,
                ]
            )
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            # Go's plain-text renderer ends the final answer with a blank line.
            self.assertEqual(result.stdout, (expected + "\n\n").encode("utf-8"))
            self.assertEqual(result.stderr, b"")
            self.assertEqual(fx.served, 1)
            self.assertEqual(len(fx.requests), 1)
            request = fx.requests[0]
            body = self.check_request(request, path, key, model)
            messages = body.get("messages")
            self.assertIsInstance(messages, list)
            self.assertEqual([m.get("role") for m in messages], ["system", "user"], messages)
            self.assertEqual(messages[1].get("content"), prompt)
            self.assertEqual(body.get("tools", []), [])
            self.check_hygiene(result, fx, request)

    def check_tool_replay(self, provider, model, path, key):
        prompt = f"Read probe.txt for {provider} and answer."
        marker = f"COMPAT-{provider.upper()}-REPLAY-731"
        final = "The probe file was read successfully."
        arguments = {"path": "probe.txt"}
        call_id = f"call_{provider}_read_1"
        tool_call = {
            "index": 0,
            "id": call_id,
            "type": "function",
            "function": {
                "name": "read_file",
                "arguments": json.dumps(arguments, separators=(",", ":")),
            },
        }
        turns = [
            [delta(tool_calls=[tool_call]), finish("tool_calls"), DONE],
            [
                delta(content="The probe "),
                delta(content="file was read successfully."),
                finish("stop"),
                DONE,
            ],
        ]
        with CompatFixture(
            provider, turns, files={"probe.txt": f"{marker}\nsecond line\n"}
        ) as fx:
            result = fx.run(
                [
                    "ask",
                    "--no-session",
                    "--text",
                    "--porcelain",
                    "--no-spinner",
                    "--tools",
                    "read_file",
                    "--yolo",  # Go does not offer manage_workspace in this mode.
                    "--max-turns",
                    "3",
                    "-p",
                    f"{provider}:{model}",
                    prompt,
                ]
            )
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertEqual(result.stdout, (final + "\n\n").encode("utf-8"))
            self.assertEqual(result.stderr, b"")
            self.assertNotIn(marker.encode("utf-8"), result.stdout)
            self.assertEqual(fx.served, 2)
            self.assertEqual(
                len(fx.requests), 2, "expected exactly one tool follow-up request"
            )
            first_request, second_request = fx.requests
            first = self.check_request(first_request, path, key, model)
            second = self.check_request(second_request, path, key, model)

            first_messages = first.get("messages")
            self.assertIsInstance(first_messages, list)
            self.assertEqual(
                [m.get("role") for m in first_messages], ["system", "user"], first_messages
            )
            self.assertEqual(first_messages[1].get("content"), prompt)
            tools = first.get("tools")
            self.assertIsInstance(tools, list)
            self.assertEqual(len(tools), 1, tools)
            spec = tools[0]
            self.assertEqual(spec.get("type"), "function")
            function = spec.get("function")
            self.assertIsInstance(function, dict)
            self.assertEqual(function.get("name"), "read_file")
            parameters = function.get("parameters")
            self.assertIsInstance(parameters, dict)
            self.assertEqual(parameters.get("required"), ["path"])
            self.assertIn("path", parameters.get("properties", {}))

            messages = second.get("messages")
            self.assertIsInstance(messages, list)
            self.assertEqual(
                [m.get("role") for m in messages],
                ["system", "user", "assistant", "tool"],
                messages,
            )
            self.assertEqual(messages[1].get("content"), prompt)
            assistant = messages[2]
            calls = assistant.get("tool_calls")
            self.assertIsInstance(calls, list)
            self.assertEqual(len(calls), 1, assistant)
            call = calls[0]
            self.assertEqual(call.get("id"), call_id)
            self.assertEqual(call.get("type"), "function")
            self.assertEqual(call.get("function", {}).get("name"), "read_file")
            self.assertEqual(
                json.loads(call["function"]["arguments"]), arguments, call
            )
            tool_result = messages[3]
            self.assertEqual(tool_result.get("tool_call_id"), call_id)
            content = tool_result.get("content")
            self.assertIsInstance(content, str)
            self.assertIn(marker, content)
            self.assertIn("second line", content)
            self.check_hygiene(result, fx, first_request, second_request)

    def test_custom_model_budget_and_reasoning_are_projected(self):
        # Go resolves the per-model cap and default effort before it streams.
        # An explicit smaller request stays smaller, and zero/unset uses the cap.
        turn = [delta(content="ok"), finish("stop"), DONE]
        with CompatFixture("lab", [turn, turn, turn]) as fx:
            cfg = fx.config.read_text().replace(
                f"    model: {LAB_MODEL}\n",
                f"    model: {LAB_MODEL}\n"
                "    max_output_tokens: 60\n"
                "    no_stream_options: true\n"
                "    models:\n"
                f"      - id: {LAB_MODEL}\n"
                "        max_output_tokens: 40\n"
                "        reasoning_efforts: [low, high]\n"
                "        default_reasoning_effort: low\n",
            )
            fx.config.write_text(cfg)
            for explicit in ([], ["--max-output-tokens", "20"], ["--max-output-tokens", "70"]):
                result = fx.run(["ask", "--no-session", "--text", *explicit, "Hello"])
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            bodies = [json.loads(request["body"]) for request in fx.requests]
            self.assertEqual([body["max_tokens"] for body in bodies], [40, 20, 40])
            self.assertEqual([body["reasoning_effort"] for body in bodies], ["low"] * 3)
            self.assertTrue(all("stream_options" not in body for body in bodies))
            self.assertTrue(all("temperature" not in body for body in bodies))

    def test_compatible_effort_suffix_resolves_model_and_vllm_controls(self):
        for provider, model in (("lab", LAB_MODEL), ("vllm", VLLM_MODEL)):
            with self.subTest(provider=provider), CompatFixture(provider, [[delta(content="ok"), finish("stop"), DONE]]) as fx:
                result = fx.run(["ask", "--no-session", "--text", "-p", f"{provider}:{model}-low", "Hello"])
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                request, = fx.requests
                body = json.loads(request["body"])
                self.assertEqual(body["model"], model)
                if provider == "lab":
                    self.assertEqual(body["reasoning_effort"], "low")
                    self.assertNotIn("chat_template_kwargs", body)
                else:
                    self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": True})
                    self.assertEqual(body["thinking_token_budget"], 1024)
                    self.assertNotIn("reasoning_effort", body)

    def test_effort_suffix_does_not_bypass_model_allowlist(self):
        with CompatFixture("lab", []) as fx:
            selected = f"{LAB_MODEL}-low"
            fx.config.write_text(fx.config.read_text().replace(
                f"    model: {LAB_MODEL}\n",
                f"    model: {selected}\n    allowed_models: [{selected}]\n",
            ))
            result = fx.run(["ask", "--no-session", "--text", "Hello"])
            self.assertNotEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertEqual(fx.requests, [])

    def test_lab_custom_streams_at_advanced_path_root(self):
        self.check_text_stream("lab", LAB_MODEL, LAB_PATH, LAB_KEY)

    def test_vllm_streams_at_advanced_path_root(self):
        self.check_text_stream("vllm", VLLM_MODEL, VLLM_PATH, VLLM_KEY)

    def test_lab_tool_replay_has_exactly_one_followup(self):
        self.check_tool_replay("lab", LAB_MODEL, LAB_PATH, LAB_KEY)

    def test_vllm_tool_replay_has_exactly_one_followup(self):
        self.check_tool_replay("vllm", VLLM_MODEL, VLLM_PATH, VLLM_KEY)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(
            f"usage: {sys.argv[0]} /absolute/path/to/term-llm [unittest options]"
        )
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
