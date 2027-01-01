#!/usr/bin/env python3
"""Local direct OpenAI Responses fixture: streaming deltas, usage and fail-closed.

Run with: python3 -B tests/providers/test_custom_responses.py /absolute/path/to/term-llm

Only a synthetic loopback server is contacted. The config uses an explicit
fake API key and temporary HOME/config directories so no real provider or
credential can be reached.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


PROVIDER = "localresponses"
MODEL = "fixture-responses"
ROUTE = f"{PROVIDER}:{MODEL}"
FAKE_KEY = "fake-a11-responses-key-3f7c9a"
FAKE_KEY_BYTES = FAKE_KEY.encode("utf-8")
PROMPT = "Reply with the synthetic a11 responses fixture."
ANSWER_PARTS = ("a11 ", "responses ", "fixture ok")
ANSWER = "".join(ANSWER_PARTS)
USAGE = {
    "input_tokens": 19,
    "output_tokens": 7,
    "total_tokens": 26,
    "input_tokens_details": {"cached_tokens": 0},
    "output_tokens_details": {"reasoning_tokens": 0},
}
EXPECTED_PATH = "/v1/responses"
REQUEST_TIMEOUT = 15


def text_delta(text: str) -> dict:
    return {
        "type": "response.output_text.delta",
        "item_id": "msg_a11",
        "output_index": 0,
        "content_index": 0,
        "delta": text,
    }


def completed_event() -> dict:
    # Real Responses completions repeat the full streamed text in output.
    # The adapter must not append it a second time after emitting deltas.
    return {
        "type": "response.completed",
        "response": {
            "id": "resp_a11_fixture",
            "object": "response",
            "status": "completed",
            "output": [{
                "id": "msg_a11",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{
                    "type": "output_text",
                    "text": ANSWER,
                    "annotations": [],
                }],
            }],
            "usage": USAGE,
        },
    }


def sse_bytes(events) -> bytes:
    chunks = []
    for event in events:
        chunks.append(f"event: {event['type']}\n".encode("utf-8"))
        chunks.append(
            b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n"
        )
    return b"".join(chunks)


def good_sse() -> bytes:
    events = [text_delta(part) for part in ANSWER_PARTS]
    events.append(completed_event())
    return sse_bytes(events)


class ResponsesServer:
    """Threaded loopback server that records every request and serves a script."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        self.script = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _record(self, method, body):
                headers = {key.lower(): value for key, value in self.headers.items()}
                authorization = self.headers.get_all("Authorization") or []
                entry = {
                    "method": method,
                    "path": self.path,
                    "headers": headers,
                    "authorization": list(authorization),
                    "body": body,
                }
                with owner.lock:
                    owner.requests.append(entry)
                return entry

            def _reply(self, status, content_type, payload):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if payload:
                        self.wfile.write(payload)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    self.close_connection = True

            def do_POST(self):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                body = self.rfile.read(length) if length > 0 else b""
                self._record("POST", body)
                if self.path != EXPECTED_PATH:
                    self._reply(404, "application/json", b'{"error":"wrong path"}')
                    return
                with owner.lock:
                    if owner.script:
                        action = owner.script.pop(0)
                    else:
                        action = (500, "application/json", b'{"error":"unexpected request"}')
                status, content_type, payload = action
                self._reply(status, content_type, payload)

            def do_GET(self):
                self._record("GET", b"")
                self._reply(405, "application/json", b'{"error":"unexpected GET"}')

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def set_script(self, actions):
        with self.lock:
            self.script = list(actions)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def write_config(root: Path, port: int) -> Path:
    config = root / "a11-responses.yaml"
    config.write_text(
        f"""default_provider: {PROVIDER}
providers:
  {PROVIDER}:
    type: openai
    model: {MODEL}
    base_url: "http://127.0.0.1:{port}/v1"
    api_key: "{FAKE_KEY}"
    models:
      - {MODEL}
""",
        encoding="utf-8",
    )
    config.chmod(0o600)
    return config


def child_env(root: Path) -> dict:
    dirs = {}
    for name in ("home", "xdg-config", "xdg-cache", "xdg-data", "tmp"):
        path = root / name
        path.mkdir(parents=True, exist_ok=True)
        dirs[name] = path
    return {
        "HOME": str(dirs["home"]),
        "XDG_CONFIG_HOME": str(dirs["xdg-config"]),
        "XDG_CACHE_HOME": str(dirs["xdg-cache"]),
        "XDG_DATA_HOME": str(dirs["xdg-data"]),
        "TMPDIR": str(dirs["tmp"]),
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }


def run_ask(binary: Path, root: Path, config: Path, env: dict, *mode: str):
    argv = [
        str(binary),
        "--config",
        str(config),
        "ask",
        "--no-session",
        *mode,
        "-p",
        ROUTE,
        PROMPT,
    ]
    return subprocess.run(
        argv,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=REQUEST_TIMEOUT,
    )


def assert_no_key_leak(result):
    for label, data in (("stdout", result.stdout), ("stderr", result.stderr)):
        assert FAKE_KEY_BYTES not in data, (label, data[-500:])


def only_new_request(server: ResponsesServer, before: int) -> dict:
    fresh = server.requests[before:]
    assert len(fresh) == 1, ("expected exactly one loopback request", fresh)
    return fresh[0]


def validate_request(entry: dict) -> dict:
    assert entry["method"] == "POST", entry
    assert entry["path"] == EXPECTED_PATH, entry["path"]
    assert entry["authorization"] == [f"Bearer {FAKE_KEY}"], entry["authorization"]
    content_type = entry["headers"].get("content-type", "").lower()
    assert "application/json" in content_type, entry["headers"]
    assert FAKE_KEY_BYTES not in entry["body"], "fake API key leaked into request body"
    body = json.loads(entry["body"].decode("utf-8"))
    assert isinstance(body, dict), body
    assert body.get("model") == MODEL, body
    assert body.get("stream") is True, body
    assert isinstance(body.get("input"), list), body
    assert PROMPT in json.dumps(body, ensure_ascii=False), body
    return body


def test_text_stream(binary: Path, root: Path, config: Path, env: dict, server):
    server.set_script([(200, "text/event-stream", good_sse())])
    before = len(server.requests)
    result = run_ask(binary, root, config, env, "--text", "--no-spinner")
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stderr == b"", result.stderr
    assert result.stdout == (ANSWER + "\n").encode("utf-8"), result.stdout
    assert result.stdout.count(ANSWER.encode("utf-8")) == 1, result.stdout
    assert b"response.completed" not in result.stdout, result.stdout
    assert_no_key_leak(result)
    validate_request(only_new_request(server, before))


def test_json_usage(binary: Path, root: Path, config: Path, env: dict, server):
    server.set_script([(200, "text/event-stream", good_sse())])
    before = len(server.requests)
    result = run_ask(binary, root, config, env, "--json", "--no-spinner")
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stderr == b"", result.stderr
    assert result.stdout.endswith(b"\n"), result.stdout
    assert_no_key_leak(result)
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert events and events[0].get("type") == "session.started", events
    deltas = [event["text"] for event in events if event.get("type") == "text.delta"]
    assert "".join(deltas) == ANSWER, (deltas, events)
    stats = next(event for event in events if event.get("type") == "stats")
    assert stats.get("input_tokens") == USAGE["input_tokens"], stats
    assert stats.get("output_tokens") == USAGE["output_tokens"], stats
    assert events[-1].get("type") == "done", events[-1]
    assert events[-1].get("tokens") == USAGE["output_tokens"], events[-1]
    validate_request(only_new_request(server, before))


def malformed_cases():
    bad_json = b'data: {"type":"response.output_text.delta","delta":"PARTIAL"\n\n'
    truncated = sse_bytes([text_delta("PARTIAL")])
    missing_response = sse_bytes([
        text_delta("PARTIAL"),
        {"type": "response.completed", "response": None},
    ])
    failed_status = sse_bytes([
        text_delta("PARTIAL"),
        {
            "type": "response.completed",
            "response": {"id": "resp_bad", "status": "failed", "output": []},
        },
    ])
    return [
        ("malformed event JSON", "text/event-stream", bad_json),
        ("truncated stream without completed", "text/event-stream", truncated),
        ("completed without response object", "text/event-stream", missing_response),
        ("completed with failed status", "text/event-stream", failed_status),
    ]


def test_malformed_fails_closed(binary: Path, root: Path, config: Path, env: dict, server):
    for name, content_type, payload in malformed_cases():
        server.set_script([(200, content_type, payload)])
        before = len(server.requests)
        result = run_ask(binary, root, config, env, "--text", "--no-spinner")
        assert result.returncode > 0, (
            name, result.returncode, result.stdout, result.stderr,
        )
        assert result.stdout == b"", (name, result.stdout, result.stderr)
        assert result.stderr != b"", (name, result.returncode)
        assert b"PARTIAL" not in result.stdout, (name, result.stdout)
        assert_no_key_leak(result)
        validate_request(only_new_request(server, before))


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)

    with tempfile.TemporaryDirectory(prefix="blood-a11-responses-") as tmp:
        root = Path(tmp)
        server = ResponsesServer()
        try:
            config = write_config(root, server.port)
            env = child_env(root)
            test_text_stream(binary, root, config, env, server)
            test_json_usage(binary, root, config, env, server)
            test_malformed_fails_closed(binary, root, config, env, server)
        finally:
            server.close()

    print(
        "OK: local OpenAI /responses streamed deltas and completed usage at the "
        "exact path without duplicated output; malformed responses failed closed"
    )


if __name__ == "__main__":
    main()
