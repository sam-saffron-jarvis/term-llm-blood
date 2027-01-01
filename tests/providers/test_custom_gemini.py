#!/usr/bin/env python3
"""Offline Gemini provider regression over a loopback SSE fixture.

Usage: python3 -B tests/providers/test_custom_gemini.py /absolute/path/to/term-llm

Only a temporary HOME/config, a synthetic 127.0.0.1 server, and a fake
credential are used. The ask posts to the native Gemini streamGenerateContent
route and must map system instructions plus streamed response text.
"""

import http.server
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


MODEL = "fixture"
API_KEY = "fixture-gemini-key-a11"
SYSTEM_MARKER = "synthetic-a11-gemini-system-role"
PROMPT = "hello"
ANSWER_PARTS = ("Gemini ", "stream OK")
EXPECTED_TEXT = "".join(ANSWER_PARTS)
EXPECTED_PATH = f"/v1/models/{MODEL}:streamGenerateContent?alt=sse"
TIMEOUT = 15


def sse_frame(event):
    payload = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return b"data: " + payload + b"\n\n"


def check(binary):
    requests = []
    lock = threading.Lock()

    frames = [
        {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": ANSWER_PARTS[0]}],
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 5,
                "candidatesTokenCount": 1,
                "totalTokenCount": 6,
            },
        },
        {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": ANSWER_PARTS[1]}],
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 5,
                "candidatesTokenCount": 3,
                "totalTokenCount": 8,
            },
        },
    ]
    payloads = [sse_frame(frame) for frame in frames]

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def record(self, raw_body):
            with lock:
                requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {key.lower(): value for key, value in self.headers.items()},
                        "body": raw_body,
                    }
                )

        def reject(self):
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"{}")
            self.close_connection = True

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            self.record(raw)
            if self.path != EXPECTED_PATH:
                self.reject()
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(sum(map(len, payloads))))
                self.send_header("Connection", "close")
                self.end_headers()
                for index, chunk in enumerate(payloads):
                    if index:
                        time.sleep(0.03)
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            self.close_connection = True

        def do_GET(self):
            self.record(b"")
            self.reject()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()

    try:
        with tempfile.TemporaryDirectory(prefix="blood-a11-gemini-") as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            xdg = root / "xdg"
            for path in (home, xdg, root / "cache", root / "data", root / "state"):
                path.mkdir(parents=True, exist_ok=True)
            config = root / "gemini-fixture.yaml"
            port = server.server_port
            config.write_text(
                "default_provider: gemini\n"
                "providers:\n"
                "  gemini:\n"
                "    type: gemini\n"
                f"    model: {MODEL}\n"
                f"    base_url: http://127.0.0.1:{port}/v1\n"
                f"    api_key: {API_KEY}\n"
                "ask:\n"
                f'  instructions: "{SYSTEM_MARKER}"\n'
                "sessions:\n"
                "  enabled: false\n",
                encoding="utf-8",
            )
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(xdg),
                "XDG_CACHE_HOME": str(root / "cache"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
                "TMPDIR": str(root),
                "LC_ALL": "C.UTF-8",
                "NO_COLOR": "1",
                "TERM": "dumb",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            argv = [
                str(binary),
                "--config",
                str(config),
                "ask",
                "--text",
                "--no-spinner",
                "--no-session",
                "-p",
                f"gemini:{MODEL}",
                PROMPT,
            ]
            result = subprocess.run(
                argv,
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TIMEOUT,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    diagnostics = result.stdout + result.stderr
    assert result.returncode == 0, (result.returncode, diagnostics[-1200:], requests)
    assert result.stdout.strip() == EXPECTED_TEXT.encode("utf-8"), (result.stdout, result.stderr)
    assert API_KEY.encode() not in diagnostics, "fixture credential leaked to output"
    assert len(requests) == 1, requests

    request = requests[0]
    assert request["method"] == "POST", request
    assert request["path"] == EXPECTED_PATH, request["path"]
    headers = request["headers"]
    assert headers.get("x-goog-api-key") == API_KEY, headers
    assert "authorization" not in headers, headers
    assert API_KEY not in request["path"], request["path"]
    assert (
        headers.get("content-type", "").split(";", 1)[0].strip().lower()
        == "application/json"
    ), headers

    body = json.loads(request["body"].decode("utf-8"))
    assert isinstance(body, dict), body
    assert "model" not in body, body

    contents = body.get("contents")
    assert isinstance(contents, list) and contents, body
    assert all(isinstance(item, dict) for item in contents), contents
    roles = [item.get("role") for item in contents]
    assert "system" not in roles and "developer" not in roles, contents
    user_text = "".join(
        part.get("text", "")
        for item in contents
        if item.get("role") == "user"
        for part in item.get("parts", [])
        if isinstance(part, dict)
    )
    assert PROMPT in user_text, contents
    assert SYSTEM_MARKER not in user_text, contents

    system_instruction = body.get("systemInstruction")
    assert isinstance(system_instruction, dict), body
    if "role" in system_instruction:
        assert system_instruction["role"] in ("system", "user"), system_instruction
    system_parts = system_instruction.get("parts")
    assert isinstance(system_parts, list) and system_parts, system_instruction
    system_text = "".join(
        part.get("text", "")
        for part in system_parts
        if isinstance(part, dict)
    )
    assert SYSTEM_MARKER in system_text, system_instruction


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: Gemini ask uses native SSE path, system instruction, text stream and API key header")
