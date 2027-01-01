#!/usr/bin/env python3
"""Run: python3 -B tests/providers/test_delegated_anthropic.py /absolute/path/to/term-llm."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


NAME = "anthropic"
MODEL = "claude-sonnet-4-6"
TOKEN = "synthetic-fixture-token-1234"
DIRECT_KEY = "synthetic-direct-key-not-for-proxy"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/anthropic/"
MESSAGES = MOUNT + "v1/messages"
PROMPT = "Report the synthetic fixture result."
ANSWER = ("Messages ", "応答 ☕")


def messages_stream():
    events = [
        {"type": "message_start", "message": {
            "id": "msg_fixture", "type": "message", "model": MODEL,
            "role": "assistant", "content": [],
            "usage": {"input_tokens": 17, "output_tokens": 1},
        }},
        {"type": "content_block_start", "index": 0,
         "content_block": {"type": "text", "text": ""}},
        *({"type": "content_block_delta", "index": 0,
           "delta": {"type": "text_delta", "text": text}} for text in ANSWER),
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 3}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                   for event in events).encode("utf-8")


def check(source):
    trace = []
    rejected = []
    bodies = []
    discovery = {"revision": 1, "providers": [{"id": NAME, "family": "inference", "routes": [{
        "name": NAME, "profile": NAME, "local_prefix": MOUNT, "websocket": False,
    }]}]}

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, data, mime="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def reject(self, status, reason):
            rejected.append(reason)
            self.reply(status, b"{}")

        def do_GET(self):
            trace.append(("GET", self.path))
            if self.path != DISCOVERY:
                return self.reject(404, "unexpected discovery path")
            if (self.headers.get_all("Authorization") != [f"Bearer {TOKEN}"] or
                    self.headers.get_all("x-api-key")):
                return self.reject(401, "invalid discovery authentication")
            self.reply(200, json.dumps(discovery).encode())

        def do_POST(self):
            trace.append(("POST", self.path))
            if self.path != MESSAGES:
                return self.reject(404, "unexpected Messages path")
            if (self.headers.get_all("x-api-key") != [TOKEN] or
                    self.headers.get_all("Authorization")):
                return self.reject(401, "invalid Messages authentication")
            if (self.headers.get_all("anthropic-version") != ["2023-06-01"] or
                    self.headers.get_content_type() != "application/json"):
                return self.reject(400, "invalid Messages protocol headers")
            try:
                length = int(self.headers.get("Content-Length", ""))
                if not 0 < length <= 1_048_576:
                    raise ValueError("invalid length")
                bodies.append(json.loads(self.rfile.read(length)))
            except ValueError:
                return self.reject(400, "invalid Messages request body")
            self.reply(200, messages_stream(), "text/event-stream")

    with tempfile.TemporaryDirectory(prefix="a33-anthropic-") as directory:
        root = Path(directory)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        binary = bin_dir / "term-llm"
        shutil.copy2(source, binary)
        assert list(bin_dir.iterdir()) == [binary], "SDK sibling must be absent"
        config = root / "config.yaml"
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.daemon_threads = False
            loopback = f"http://127.0.0.1:{server.server_port}"
            config.write_text(f"""default_provider: {NAME}
providers:
  {NAME}:
    type: {NAME}
    model: {MODEL}
    base_url: {loopback}/unexpected-direct/v1
    api_key: {DIRECT_KEY}
proxy:
  url: {loopback}
  token: {TOKEN}
  providers: [{NAME}]
""", encoding="utf-8")
            config.chmod(0o600)
            env = {"HOME": str(root), "PATH": str(bin_dir), "LC_ALL": "C.UTF-8",
                   "TMPDIR": str(root), "XDG_CONFIG_HOME": str(root / ".config"),
                   "XDG_DATA_HOME": str(root / ".data"), "XDG_CACHE_HOME": str(root / ".cache")}
            thread = threading.Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            try:
                result = subprocess.run(
                    [binary, "--config", config, "ask", "--no-session", "--json", "--no-spinner",
                     "--no-search", "--tools", "none", "-p", f"{NAME}:{MODEL}", PROMPT],
                    env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=12,
                )
            finally:
                server.shutdown()
                thread.join()

    assert not rejected, rejected
    assert trace == [("GET", DISCOVERY), ("POST", MESSAGES)], "unexpected request sequence"
    assert result.returncode == 0, f"ask failed with exit {result.returncode}"
    assert all(secret not in result.stdout + result.stderr for secret in (TOKEN, DIRECT_KEY)), (
        "credentials leaked in CLI output"
    )
    body, = bodies
    assert body["model"] == MODEL and body["stream"] is True
    assert type(body["max_tokens"]) is int and body["max_tokens"] > 0
    assert "stream_options" not in body
    assert any(turn["role"] == "user" and any(
        block["type"] == "text" and block["text"] == PROMPT for block in turn["content"]
    ) for turn in body["messages"]), "prompt missing from Messages content blocks"

    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    kinds = [row["type"] for row in rows]
    assert kinds[-2:] == ["stats", "done"] and kinds.count("stats") == 1 and "error" not in kinds
    assert "".join(row["text"] for row in rows if row["type"] == "text.delta") == "".join(ANSWER)
    assert (rows[-2]["input_tokens"], rows[-2]["output_tokens"], rows[-1]["tokens"]) == (17, 3, 3)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: delegated Anthropic Messages SSE and usage without the provider SDK")
