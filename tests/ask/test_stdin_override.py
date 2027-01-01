#!/usr/bin/env python3
"""Exercise ask's --inline-max-bytes via an isolated loopback completion."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from queue import Empty, SimpleQueue
import subprocess
import sys
import tempfile
import threading


FLAG = "--inline-max-bytes"
QUESTION = "How is this input represented?"
ANSWER = b"override fixture answer"
MARKER = b"a38-override-synthetic-stdin:"
NOTICE = '[User uploaded file: "stdin.txt"'
COMPLETIONS = "/v1/chat/completions"


def event_stream():
    chunk = {"id": "a38-override", "object": "chat.completion.chunk", "model": "fixture"}
    events = [
        dict(chunk, choices=[{"index": 0, "delta": {"role": "assistant", "content": ANSWER.decode()},
                              "finish_reason": None}]),
        dict(chunk, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
    ]
    return b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events) + b"data: [DONE]\n\n"


def check(binary, root):
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "TERM": "dumb", "LC_ALL": "C.UTF-8",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for name, directory in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                            ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                            ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
                            ("TMPDIR", "tmp")):
        path = root / directory
        path.mkdir(mode=0o700)
        env[name] = str(path)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir(mode=0o700)
    requests = SimpleQueue()
    response = event_stream()

    class QuietServer(HTTPServer):
        def handle_error(self, *_):
            pass

    class Stub(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.put((self.command, self.path, b""))
            self.send_error(404)

        do_HEAD = do_OPTIONS = do_GET

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if not 0 <= length <= 131072:
                requests.put(("POST", self.path, b""))
                self.send_error(400)
                return
            try:
                body = self.rfile.read(length)
            except OSError:
                requests.put(("POST", self.path, b""))
                return
            requests.put(("POST", self.path, body))
            if self.path != COMPLETIONS or len(body) != length:
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with QuietServer(("127.0.0.1", 0), Stub) as server:
        def write_config(inline_limit):
            config.write_text(
                "default_provider: fixture-local\n"
                "providers:\n"
                "  fixture-local:\n"
                "    type: openai_compatible\n"
                "    model: fixture\n"
                "    api_key: fixture-a38-override-key\n"
                f"    base_url: http://127.0.0.1:{server.server_port}/v1\n"
                "ask:\n"
                f"  stdin_inline_max_bytes: {inline_limit}\n"
                "  stdin_max_bytes: 32768\n",
                encoding="utf-8",
            )

        def run(label, argv, size, *, expected):
            payload = MARKER + b"x" * (size - len(MARKER))
            try:
                result = subprocess.run(
                    [str(binary), "ask", "--no-session", "-p", "fixture-local:fixture",
                     "--text", "--tools", "none", *argv],
                    cwd=root, env=env, input=payload, capture_output=True, timeout=15,
                )
            except subprocess.TimeoutExpired:
                raise AssertionError(f"{label}: ask timed out") from None
            captured = []
            while True:
                try:
                    captured.append(requests.get_nowait())
                except Empty:
                    break

            if isinstance(expected, bytes):
                assert not captured, f"{label}: refusal contacted the provider"
                assert result.returncode > 0, f"{label}: ask did not exit with an error"
                assert expected in result.stderr, f"{label}: missing limit or option diagnostic"
                assert MARKER not in result.stdout + result.stderr, f"{label}: refusal exposed stdin"
                return

            assert result.returncode == 0, f"{label}: successful ask expected (exit {result.returncode})"
            assert ANSWER in result.stdout, f"{label}: completion not rendered"
            assert len(captured) == 1, f"{label}: expected exactly one provider request"
            method, path, body = captured[0]
            assert (method, path) == ("POST", COMPLETIONS), f"{label}: wrong provider route"
            text = "\n".join(msg["content"] for msg in json.loads(body)["messages"] if msg["role"] == "user")
            assert QUESTION in text, f"{label}: question lost"
            if "--" in argv:
                assert f"{QUESTION} {FLAG}=32K" in text, f"{label}: literal option stripped"
            if expected == "inline":
                assert payload in body, f"{label}: expected complete inline stdin"
                assert NOTICE not in text, f"{label}: inline request contained a stage notice"
            else:
                assert expected == "staged"
                assert NOTICE in text and f"size: {size} bytes" in text, (
                    f"{label}: expected sized stdin stage notice"
                )
                assert MARKER not in body, f"{label}: staged stdin leaked to the provider"

        write_config(4096)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            run("YAML without override", [QUESTION], 16384, expected="staged")
            run("detached 32K replaces YAML", [FLAG, "32K", QUESTION], 16384, expected="inline")
            run("SI exact threshold", [f"{FLAG}=32K", QUESTION], 32000, expected="inline")
            run("SI one byte over", [f"{FLAG}=32K", QUESTION], 32001, expected="staged")
            run("IEC at hard cap", [f"{FLAG}=32KiB", QUESTION], 32768, expected="inline")
            run("IEC leaves hard cap intact", [f"{FLAG}=32KiB", QUESTION], 32769,
                expected=b"stdin_max_bytes")
            run("detached wins", [f"{FLAG}=32K", FLAG, "1024", QUESTION], 2048, expected="staged")
            run("attached wins", [FLAG, "1024", f"{FLAG}=32K", QUESTION], 2048, expected="inline")
            run("trimmed decimal exact", [FLAG, "  1.5 kB  ", QUESTION], 1500, expected="inline")
            run("trimmed decimal one byte over", [FLAG, "  1.5 kB  ", QUESTION], 1501, expected="staged")
            run("blank override inherits YAML", [FLAG, "  ", QUESTION], 8192, expected="staged")
            run("literal after --", ["--", QUESTION, f"{FLAG}=32K"], 16384, expected="staged")

            for label, argv in (
                ("invalid unit", [f"{FLAG}=4quux", QUESTION]),
                ("missing value", [QUESTION, FLAG]),
                ("zero", [f"{FLAG}=0", QUESTION]),
                ("overflow", [f"{FLAG}=18446744073709551616", QUESTION]),
                ("above configured hard cap", [f"{FLAG}=32769", QUESTION]),
            ):
                run(label, argv, 128, expected=FLAG.encode())

            write_config(32769)
            run("override cannot repair invalid YAML pair", [f"{FLAG}=32K", QUESTION], 128,
                expected=b"stdin_inline_max_bytes")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python3 -B tests/ask/test_stdin_override.py /path/to/term-llm")
    executable = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="term-llm-a38-override-", dir="/tmp") as directory:
        check(executable, Path(directory))
    print("OK: ask inline override controls staging without bypassing the hard cap")
