#!/usr/bin/env python3
"""Check Go-compatible caller attribution on native OpenRouter ask and models.

Run: python3 -B tests/providers/test_delegated_catalog_tagchat.py /absolute/path/to/term-llm
"""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


NAME = "openrouter"
MODEL = "fixture/tag-chat"
PROMPT = "Reply through the synthetic tagged route."
ANSWER = "Tagged OpenRouter reply."
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/openrouter/"
CHAT = MOUNT + "chat/completions"
CATALOG = MOUNT + "models"


def check(binary):
    token = "sk-tlp-" + "0123456789abcdef" * 4  # Synthetic, canonical token shape.
    tag = "Wave2.chat_9-test"
    # Go proxyprofile.TagCallerToken appends a literal dot and the unchanged label.
    expected_auth = f"Bearer {token}.{tag}"
    requests = []
    discovery = {"revision": 1, "providers": [{
        "id": NAME, "family": "inference",
        "routes": [{"name": NAME, "profile": NAME, "local_prefix": MOUNT, "websocket": False}],
    }]}
    base = {"id": "chatcmpl-a34", "object": "chat.completion.chunk", "model": MODEL}
    events = [
        dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "content": ANSWER}}]),
        dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
    ]
    sse = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    replies = {
        ("GET", DISCOVERY): ("application/json", json.dumps(discovery).encode()),
        ("POST", CHAT): ("text/event-stream", sse.encode()),
        ("GET", CATALOG): ("application/json", json.dumps({"data": [{"id": MODEL}]}).encode()),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, request_body):
            authorized = self.headers.get_all("Authorization") == [expected_auth]
            leaked = token.encode() in request_body or token in self.path or any(
                token in value for key, value in self.headers.items() if key.lower() != "authorization"
            )
            route = (self.command, self.path)
            # Retain only safe route IDs and booleans, never raw paths or headers.
            requests.append((route if route in replies else None, authorized, leaked))
            status = 200
            if not authorized:
                status = 401
            elif leaked or route not in replies:
                status = 404
            content_type, body = replies[route] if status == 200 else ("application/json", b"{}")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.respond(b"")

        def do_POST(self):
            self.respond(self.rfile.read(int(self.headers.get("Content-Length", "0"))))

    with tempfile.TemporaryDirectory(prefix="blood-a34-tagchat-") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(temp)
        env = {"TERM": "dumb", "LC_ALL": "C.UTF-8", "NO_COLOR": "1",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for variable in ("HOME", "PATH", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                         "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
            directory = root / variable.lower()
            directory.mkdir(mode=0o700)
            env[variable] = str(directory)
        exe = Path(env["PATH"]) / "term-llm"
        shutil.copy2(binary, exe)  # Only the executable; no SDK on PATH or beside it.
        origin = f"http://127.0.0.1:{server.server_port}"
        for name in ("http_proxy", "https_proxy", "all_proxy"):
            env[name] = env[name.upper()] = origin
        env["no_proxy"] = env["NO_PROXY"] = "127.0.0.1"
        config = root / "fixture.yaml"
        config.write_text(f"""default_provider: {NAME}
providers:
  {NAME}:
    type: {NAME}
    model: {MODEL}
    base_url: {origin}/direct-trap
proxy:
  url: {origin}
  token: {token}
  tag: {tag}
  providers: [{NAME}]
""", encoding="utf-8")

        def run(args, expected):
            start = len(requests)
            result = subprocess.run(
                [str(exe), "--config", str(config), "--no-session", *args],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
            )
            assert token.encode() not in result.stdout + result.stderr, "proxy token leaked in CLI output"
            assert requests[start:] == [(route, True, False) for route in expected], (
                "expected only delegated requests, each with one correctly tagged Authorization header"
            )
            assert result.returncode == 0, f"CLI failed (exit {result.returncode})"
            return result.stdout

        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            answer = run(["ask", "--text", "--no-spinner", "--no-search", "--tools", "none",
                          "-p", f"{NAME}:{MODEL}", PROMPT], [("GET", DISCOVERY), ("POST", CHAT)])
            assert answer.strip() == ANSWER.encode(), "wrong streamed answer"
            catalog = run(["models", "-p", NAME, "--refresh", "--json"],
                          [("GET", DISCOVERY), ("GET", CATALOG)])
            try:
                ids = [row["id"] for row in json.loads(catalog)]
            except (ValueError, TypeError, KeyError):
                raise AssertionError("invalid models JSON") from None
            assert ids == [MODEL], "wrong catalog model IDs"
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: Go-compatible OpenRouter caller tag on discovery, ask and models without SDK")
