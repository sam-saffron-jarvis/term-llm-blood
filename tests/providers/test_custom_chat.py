#!/usr/bin/env python3
"""Actual PTY chat over a custom OpenAI-compatible provider fixture.

Run with: python3 -B tests/providers/test_custom_chat.py /absolute/path/to/term-llm

Only a temporary HOME, a synthetic loopback provider, and a synthetic local
file are used. The built-in @developer agent is launched through `-p
lab:fixture`; the fixture streams one read_file tool call, then a visible
answer. The test asserts the file tool succeeded once, the answer rendered,
and no request or tool call was duplicated.
"""

import http.server
import json
from pathlib import Path
import sys
import tempfile
import threading

from chat_driver import _turn_packets
from chat_session_fixture import Terminal


PROVIDER = "lab"
MODEL = "fixture"
PROMPT = "Read the first line of the fixture note and answer."
ANSWER = "CHAT-ANSWER: the fixture note was read successfully."
NOTE_NAME = "chat-note.txt"
FILE_MARKER = "CHAT-FILE-MARKER-731"
HIDDEN_LINE = "CHAT-HIDDEN-SECOND-LINE"
CALL_ID = "chat-read"
TIMEOUT = 12


class FixtureProvider:
    """Loopback OpenAI-compatible provider with a timed synthetic SSE script."""

    def __init__(self, root, turns):
        self.root = root
        self.turns = turns
        self.requests = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._server = self._thread = None
        self.config = root / "fixture.yaml"

    def __enter__(self):
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 3

            def log_message(self, *_):
                pass

            def do_POST(self):
                self.close_connection = True
                if self.path != "/v1/chat/completions":
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers["Content-Length"])
                    if length <= 0 or length > 4 * 1024 * 1024:
                        raise ValueError("invalid length")
                    request = json.loads(self.rfile.read(length))
                except (KeyError, TypeError, ValueError):
                    self.send_error(400)
                    return
                with owner._lock:
                    index = len(owner.requests)
                    owner.requests.append(request)
                if index >= len(owner.turns):
                    self.send_error(409)
                    return
                packets = _turn_packets(owner.turns[index])
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for packet in packets:
                        if owner._stop.is_set():
                            return
                        if packet:
                            self.wfile.write(
                                f"{len(packet):x}\r\n".encode() + packet + b"\r\n")
                            self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = False

        self._server = Server(("127.0.0.1", 0), Handler)
        self.config.write_text(
            f"default_provider: {PROVIDER}\n"
            "providers:\n"
            f"  {PROVIDER}:\n"
            "    type: openai_compatible\n"
            f"    model: {MODEL}\n"
            f"    base_url: http://127.0.0.1:{self._server.server_port}/v1\n"
            "    api_key: fixture\n",
            encoding="utf-8",
        )
        self.config.chmod(0o600)
        self._thread = threading.Thread(
            target=self._server.serve_forever, args=(0.02,), daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)
            assert not self._thread.is_alive(), "fixture server did not stop"


def check_followup(initial, followup, arguments):
    for request in (initial, followup):
        assert request.get("model") == MODEL, request.get("model")
        names = [
            entry["function"]["name"]
            for entry in request.get("tools", [])
            if entry.get("type") == "function"
            and isinstance(entry.get("function"), dict)
        ]
        assert "read_file" in names, names
        systems = [
            message.get("content", "")
            for message in request.get("messages", [])
            if message.get("role") == "system"
        ]
        assert any("You are a developer agent" in system for system in systems), systems

    user, = [m for m in initial["messages"] if m.get("role") == "user"]
    context, sep, prompt = user["content"].partition("\n</developer>\n\n")
    assert sep and prompt == PROMPT, user
    assert context.startswith("<developer>\nConversation started at "), context
    assert "This timestamp is fixed and does not update during the conversation." in context, context
    assert context.endswith("\n</update_plan_guidance>"), context
    assert context.count("<developer>") == 1, context
    assert not [m for m in initial["messages"] if m.get("role") == "tool"], initial

    # The follow-up must extend the first request with exactly one assistant
    # tool call and one matching tool receipt, with no repeated history.
    assert followup["messages"][:-2] == initial["messages"], followup["messages"]
    assistant, result = followup["messages"][-2:]
    assert assistant.get("role") == "assistant", assistant
    calls = assistant.get("tool_calls") or []
    assert len(calls) == 1, calls
    call = calls[0]
    assert call.get("id") == CALL_ID, call
    assert call.get("type") == "function", call
    assert call.get("function", {}).get("name") == "read_file", call
    assert json.loads(call["function"]["arguments"]) == arguments, call
    assert result.get("role") == "tool", result
    assert result.get("tool_call_id") == CALL_ID, result
    assert result.get("content") == f"1: {FILE_MARKER}", result
    assert sum(m.get("role") == "tool" for m in followup["messages"]) == 1, followup


def check(binary, root):
    note = root / NOTE_NAME
    note.write_text(f"{FILE_MARKER}\n{HIDDEN_LINE}\n", encoding="utf-8")
    arguments = {"path": str(note), "start_line": 1, "end_line": 1}
    turns = [
        {"calls": [(CALL_ID, "read_file", arguments)]},
        [ANSWER],
    ]
    with FixtureProvider(root, turns) as fixture:
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(root),
            "XDG_CONFIG_HOME": str(root / ".config"),
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "LC_ALL": "C.UTF-8",
            "SHELL": "/bin/sh",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        argv = [
            str(binary), "--config", str(fixture.config), "chat",
            "--no-session", "@developer", "-p", f"{PROVIDER}:{MODEL}",
        ]
        tty = Terminal(binary, argv, env, root, rows=30, cols=160)
        try:
            tty.expect_idle(timeout=TIMEOUT)
            assert not fixture.requests, fixture.requests

            tty.send((PROMPT + "\r").encode())
            tty.expect(ANSWER, timeout=TIMEOUT)
            tty.expect_idle(timeout=TIMEOUT)

            screen = tty.screen()
            rows = screen.splitlines()
            prompt_rows = [i for i, row in enumerate(rows) if PROMPT in row]
            answer_rows = [i for i, row in enumerate(rows) if ANSWER in row]
            tool_rows = [
                i for i, row in enumerate(rows)
                if row.strip().startswith("● read_file")
            ]
            assert len(prompt_rows) == 1, screen
            assert len(tool_rows) == 1, screen
            assert len(answer_rows) == 1, screen
            assert prompt_rows[0] < tool_rows[0] < answer_rows[0], screen
            assert NOTE_NAME in rows[tool_rows[0]], rows[tool_rows[0]]
            assert "○ read_file" not in screen, screen
            assert "Allow read_file?" not in screen, screen
            assert screen.count("read_file") == 1, screen
            assert FILE_MARKER not in screen and HIDDEN_LINE not in screen, screen

            assert len(fixture.requests) == 2, fixture.requests
            initial, followup = list(fixture.requests)
            check_followup(initial, followup, arguments)

            tty.send(b"/quit\r")
            tty.finish()
            assert len(fixture.requests) == 2, fixture.requests
        finally:
            tty.close()
        assert len(fixture.requests) == 2, fixture.requests


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="chat-") as temp:
        check(binary, Path(temp).resolve())
    print("OK: PTY chat runs a custom lab:fixture file tool once and shows its answer")
