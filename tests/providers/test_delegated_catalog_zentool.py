#!/usr/bin/env python3
"""Replay one Zen Chat Completions tool call via the SDK-free delegated CLI."""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/zen/"
CHAT = MOUNT + "chat/completions"
TOKEN = "synthetic-zentool-token"
DIRECT_KEY = "synthetic-unexpected-direct-key"
MODEL = "fixture/zentool"
PROMPT = "Read only line two of zen-note.txt."
ANSWER = "The Zen fixture note was read."
CALL_ID = "call-zen-read"
ARGS = {"path": "zen-note.txt", "start_line": 2, "end_line": 2}
ARGUMENTS = json.dumps(ARGS, separators=(",", ":"))
LINE = 'Zen 34: "replay" & café'


def stream(deltas, stop):
    chunks = []
    for delta, finish in [(d, None) for d in deltas] + [({}, stop)]:
        event = {
            "id": "chatcmpl-zentool", "object": "chat.completion.chunk",
            "created": 1767000000, "model": MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        chunks.append(f"data: {json.dumps(event)}\n\n".encode())
    return b"".join(chunks) + b"data: [DONE]\n\n"


def check(binary, root):
    requests, posts = [], []
    discovery = {"revision": 1, "providers": [{
        "id": "zen", "family": "inference", "config": {"allowed_models": [MODEL]},
        "routes": [{"name": "zen", "profile": "zen", "local_prefix": MOUNT, "websocket": False}],
    }]}
    call = stream([
        {"role": "assistant", "tool_calls": [{
            "index": 0, "id": CALL_ID, "type": "function",
            "function": {"name": "read_file", "arguments": ARGUMENTS[:17]},
        }]},
        {"tool_calls": [{"index": 0, "function": {"arguments": ARGUMENTS[17:]}}]},
    ], "tool_calls")
    answer = stream([{"role": "assistant"}, {"content": ANSWER}], "stop")

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def reply(self, status, payload=b"{}", media="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def accepts(self, expected):
            requests.append((self.command, self.path))
            if self.path != expected:
                self.reply(404)
            elif self.headers.get_all("Authorization") != [f"Bearer {TOKEN}"]:
                self.reply(401)
            else:
                return True
            return False

        def do_GET(self):
            if self.accepts(DISCOVERY):
                self.reply(200, json.dumps(discovery).encode())

        def do_POST(self):
            if not self.accepts(CHAT):
                return
            if len(posts) >= 2:
                self.reply(409)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1 << 20:
                    raise ValueError("invalid body length")
                raw = self.rfile.read(length)
                if any(secret.encode() in raw for secret in (TOKEN, DIRECT_KEY)):
                    raise ValueError("credential in request body")
                posts.append(json.loads(raw))
            except (ValueError, TimeoutError):
                self.reply(400)
                return
            self.reply(200, call if len(posts) == 1 else answer, "text/event-stream")

    bindir = root / "bin"
    bindir.mkdir()
    exe = bindir / "term-llm"
    shutil.copy2(binary, exe)  # Sole executable available in the fixture PATH.
    (root / ARGS["path"]).write_text(f"not line two\n{LINE}\nnot line two either\n", encoding="utf-8")
    config = root / "fixture.yaml"
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        config.write_text(f"""default_provider: zen
providers:
  zen:
    model: {MODEL}
    allowed_models: [{MODEL}]
    base_url: {origin}/unexpected-direct
    api_key: {DIRECT_KEY}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [zen]
""", encoding="utf-8")
        env = dict(HOME=str(root), PATH=str(bindir), TMPDIR=str(root), TERM="dumb",
                   LC_ALL="C.UTF-8", TERM_LLM_SKIP_UPDATE_CHECK="1", no_proxy="127.0.0.1",
                   http_proxy=origin, https_proxy=origin, all_proxy=origin)
        for part in ("CONFIG", "CACHE", "DATA", "STATE", "RUNTIME"):
            directory = root / part.lower()
            directory.mkdir(mode=0o700)
            env[f"XDG_{part}" + ("_DIR" if part == "RUNTIME" else "_HOME")] = str(directory)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            result = subprocess.run([
                exe, "--config", config, "--no-session", "ask", "--porcelain", "--no-spinner",
                "--no-search", "-p", f"zen:{MODEL}", "--tools", "read_file", PROMPT,
            ], cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        finally:
            server.shutdown()
            thread.join()

    output = result.stdout + result.stderr
    assert all(secret.encode() not in output for secret in (TOKEN, DIRECT_KEY)), "credential in CLI output"
    assert result.returncode == 0, (result.returncode, result.stderr[:400], requests)
    assert result.stdout == (ANSWER + "\n\n").encode(), "wrong final streamed answer"
    get, post = ("GET", DISCOVERY), ("POST", CHAT)
    assert requests in ([get, post, post], [get, post, get, post]), requests
    first, replay = posts
    for body in posts:
        assert body["model"] == MODEL and body["stream"] is True
        assert sorted((t["type"], t["function"]["name"]) for t in body["tools"]) == [
            ("function", "manage_workspace"), ("function", "read_file"),
        ]
    initial = first["messages"]
    assert [m for m in initial if m["role"] == "user"] == [{"role": "user", "content": PROMPT}]
    assert not any(m["role"] in ("assistant", "tool") for m in initial)
    assert replay["messages"][:-2] == initial
    assistant, receipt = replay["messages"][-2:]
    assert assistant["role"] == "assistant"
    assert assistant["tool_calls"] == [{
        "id": CALL_ID, "type": "function", "function": {"name": "read_file", "arguments": ARGUMENTS},
    }]
    assert receipt == {"role": "tool", "tool_call_id": CALL_ID, "content": f"2: {LINE}"}


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="zentool-") as directory:
        check(Path(sys.argv[1]).resolve(strict=True), Path(directory))
    print("OK: delegated Zen replays one read_file call and its exact result without an SDK helper")
