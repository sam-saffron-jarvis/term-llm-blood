#!/usr/bin/env python3
"""SDK-free OpenRouter ask: stream a tool call and verify its exact replay.

Run with: python3 -B tests/providers/test_delegated_tools.py /absolute/path/to/term-llm
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/openrouter/"
CHAT = MOUNT + "chat/completions"
TOKEN = "synthetic-fixture-token-1234"
MODEL = "fixture/tools"
PROMPT = "Read only line two of note.txt."
ANSWER = "The fixture note was read."
CALL_ID = "call-read"
ARGS = {"path": "note.txt", "start_line": 2, "end_line": 2}
LINE = 'wharf 731: "ferry" & café'


def stream(deltas, stop):
    def event(delta, reason):
        return {
            "id": "chatcmpl-tools", "object": "chat.completion.chunk",
            "created": 1767000000, "model": MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }

    events = [event(delta, None) for delta in deltas] + [event({}, stop)]
    return b"".join(f"data: {json.dumps(item)}\n\n".encode() for item in events) + b"data: [DONE]\n\n"


def check(binary, root):
    requests, posts = [], []
    discovery = {"revision": 1, "providers": [{
        "id": "openrouter", "family": "inference", "routes": [{
            "name": "openrouter", "profile": "openrouter",
            "local_prefix": MOUNT, "websocket": False,
        }],
    }]}
    answer = stream([{"role": "assistant"}, {"content": ANSWER}], "stop")
    arguments = json.dumps(ARGS, separators=(",", ":"))
    call = stream([
        {"role": "assistant", "tool_calls": [{
            "index": 0, "id": CALL_ID, "type": "function",
            "function": {"name": "read_file", "arguments": arguments[:17]},
        }]},
        {"tool_calls": [{"index": 0, "function": {"arguments": arguments[17:]}}]},
    ], "tool_calls")

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            pass

        def record(self, expected):
            requests.append((self.command, self.path))
            if self.path != expected:
                self.send_error(404)
                return False
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                self.send_error(401)
                return False
            return True

        def reply(self, media, body):
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.record(DISCOVERY):
                self.reply("application/json", json.dumps(discovery).encode())

        def do_POST(self):
            if not self.record(CHAT):
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1 << 20:
                    raise ValueError("invalid body length")
                posts.append(json.loads(self.rfile.read(length)))
            except ValueError:
                self.send_error(400)
                return
            if len(posts) > 2:
                self.send_error(409)
                return
            self.reply("text/event-stream", call if len(posts) == 1 else answer)

    bindir = root / "bin"
    bindir.mkdir()
    exe = bindir / "term-llm"
    shutil.copy2(binary, exe)  # This is the only executable in the isolated PATH.
    (root / ARGS["path"]).write_text(f"never read line one\n{LINE}\nnever read line three\n", encoding="utf-8")
    config = root / "config.yaml"
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        config.write_text(
            "default_provider: openrouter\nproviders:\n  openrouter:\n"
            f"    base_url: {origin}/unexpected-direct\n    api_key: synthetic-direct-only\n"
            f"proxy:\n  url: {origin}\n  token: {TOKEN}\n  providers: [openrouter]\n",
            encoding="utf-8",
        )
        env = {"HOME": str(root), "PATH": str(bindir), "TMPDIR": str(root), "LANG": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "no_proxy": "127.0.0.1",
               "http_proxy": origin, "https_proxy": origin, "all_proxy": origin}
        for part in ("CONFIG", "CACHE", "DATA", "STATE", "RUNTIME"):
            directory = root / part.lower()
            directory.mkdir(mode=0o700)
            env[f"XDG_{part}" + ("_HOME" if part != "RUNTIME" else "_DIR")] = str(directory)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run([
                str(exe), "--config", str(config), "--no-session", "ask", "--porcelain", "--no-spinner",
                "--no-search", "-p", f"openrouter:{MODEL}", "--tools", "read_file", PROMPT,
            ], cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=15)
        finally:
            server.shutdown()
            thread.join()

    assert TOKEN not in result.stdout + result.stderr, "proxy token leaked by ask"
    assert result.returncode == 0, (result.returncode, result.stderr[:1000], requests)
    assert result.stdout == ANSWER + "\n\n", result.stdout
    # Discovery can be reused or repeated when the continuation starts.
    assert requests in (
        [("GET", DISCOVERY), ("POST", CHAT), ("POST", CHAT)],
        [("GET", DISCOVERY), ("POST", CHAT), ("GET", DISCOVERY), ("POST", CHAT)],
    ), requests
    first, replay = posts
    for body in posts:
        assert body["model"] == MODEL and body["stream"] is True
        assert sorted((tool["type"], tool["function"]["name"]) for tool in body["tools"]) == [
            ("function", "manage_workspace"), ("function", "read_file"),
        ]
    initial = first["messages"]
    assert [m for m in initial if m["role"] == "user"] == [{"role": "user", "content": PROMPT}]
    assert not any(m["role"] in ("assistant", "tool") for m in initial)
    assert replay["messages"][:-2] == initial, replay["messages"]
    assistant, receipt = replay["messages"][-2:]
    assert assistant["role"] == "assistant"
    tool, = assistant["tool_calls"]
    assert tool["id"] == CALL_ID and tool["type"] == "function", tool
    assert tool["function"] == {"name": "read_file", "arguments": arguments}, tool
    assert receipt == {"role": "tool", "tool_call_id": CALL_ID, "content": f"2: {LINE}"}, receipt


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="tools-") as directory:
        check(Path(sys.argv[1]).resolve(strict=True), Path(directory))
    print("OK: SDK-free OpenRouter ask replays one read_file call and its exact result")
