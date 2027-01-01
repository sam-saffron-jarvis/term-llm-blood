#!/usr/bin/env python3
"""Run: python3 -B tests/providers/test_delegated_status.py /absolute/path/to/term-llm."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


NAME = "openrouter"
MODEL = "fixture-a33-model"
TOKEN = "synthetic-fixture-token-1234"
DETAIL = "fixture-private-a33-upstream-detail"
ANSWER = "Synthetic delegated answer."
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = f"/fixture/{NAME}/"
CHAT = MOUNT + "chat/completions"


def chunk(delta, finish=None):
    data = {
        "id": "chatcmpl-a33", "object": "chat.completion.chunk", "model": MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return b"data: " + json.dumps(data).encode() + b"\n\n"


def check(binary, case):
    requests = []
    partial = chunk({"role": "assistant", "content": "Unfinished answer."})
    if isinstance(case, int):
        # Retry-After: 0 exposes retry behavior without a long wait.
        status, mime = case, "application/json"
        body = json.dumps({"error": {"message": f"{DETAIL} {TOKEN}"}}).encode()
    else:
        status, mime = 200, "text/event-stream"
        if case == "success":
            body = (chunk({"role": "assistant", "content": ANSWER})
                    + chunk({}, "stop") + b"data: [DONE]\n\n")
        elif case == "short body":
            body = partial + b'data: {"error":"' + DETAIL.encode()
        else:
            body = partial  # Clean HTTP EOF, but no terminal SSE frame.

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def reply(self, code, mime_type, payload, *, short=False):
            self.send_response(code)
            self.send_header("Content-Type", mime_type)
            self.send_header("Content-Length", str(len(payload) + (100 if short else 0)))
            self.send_header("Connection", "close")
            if code in (429, 503):
                self.send_header("Retry-After", "0")
            self.end_headers()
            self.close_connection = True
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def authorized(self):
            ok = self.headers.get("Authorization") == f"Bearer {TOKEN}"
            requests.append((self.command, self.path, ok))
            return ok

        def do_GET(self):
            if not self.authorized() or self.path != DISCOVERY:
                self.reply(404, "application/json", b"{}")
                return
            doc = {"revision": 1, "providers": [{
                "id": NAME, "family": "inference", "routes": [{
                    "name": NAME, "profile": NAME, "local_prefix": MOUNT, "websocket": False,
                }],
            }]}
            self.reply(200, "application/json", json.dumps(doc).encode())

        def do_POST(self):
            if not self.authorized() or self.path != CHAT:
                self.reply(404, "application/json", b"{}")
                return
            self.rfile.read(int(self.headers["Content-Length"]))
            self.reply(status, mime, body, short=case == "short body")

        # Catch any attempted external HTTPS fallback without forwarding it.
        do_CONNECT = do_GET

    with tempfile.TemporaryDirectory(prefix="a33-status-") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(tmp)
        env = {"TERM": "dumb", "NO_COLOR": "1", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for key in ("HOME", "PATH", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        exe = Path(env["PATH"]) / "term-llm"
        shutil.copy2(binary, exe)  # No provider-sdk in PATH or next to the executable.
        origin = f"http://127.0.0.1:{server.server_port}"
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "config.yaml"
        config.write_text(f"""\
default_provider: {NAME}
providers:
  {NAME}:
    model: {MODEL}
    base_url: {origin}/blocked-direct
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [{NAME}]
""", encoding="utf-8")
        config.chmod(0o600)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            result = subprocess.run(
                [str(exe), "--config", str(config), "--no-session", "ask", "--text",
                 "--no-spinner", "--tools", "none", "-p", f"{NAME}:{MODEL}", "Hello"],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=20,
            )
        finally:
            server.shutdown()
            thread.join()

    output = result.stdout + result.stderr
    assert TOKEN not in output and DETAIL not in output, (case, "leaked fixture detail")
    assert requests == [("GET", DISCOVERY, True), ("POST", CHAT, True)], (case, requests)
    if case == "success":
        assert result.returncode == 0 and result.stdout == ANSWER + "\n", (case, result.returncode)
        assert not result.stderr, (case, "unexpected diagnostic")
    else:
        assert result.returncode > 0 and not result.stdout, (case, result.returncode)
        assert len(result.stderr.strip().splitlines()) == 1, (case, "expected one quiet diagnostic")
        assert "provider-sdk" not in result.stderr.lower(), (case, "attempted SDK fallback")
        if isinstance(case, int):
            assert f"HTTP {case}" in result.stderr, (case, "diagnostic omitted HTTP status")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    for scenario in ("success", 429, 503, "missing terminator", "short body"):
        check(Path(sys.argv[1]), scenario)
    print("OK: SDK-free delegated 429/503 and interrupted streams fail quietly without replay")
