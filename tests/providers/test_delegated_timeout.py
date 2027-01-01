#!/usr/bin/env python3
"""A delegated discovery deadline must discard the pending inference POST."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


NAME = "openrouter"
MODEL = "fixture-timeout-model"
TOKEN = "synthetic-fixture-token-1234"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = f"/fixture/{NAME}/"
CHAT = MOUNT + "chat/completions"
ANSWER = "quick delegated answer"


def check(binary):
    release = threading.Event()
    discovery_replied = threading.Event()
    post_arrived = threading.Event()
    requests = []
    lock = threading.Lock()
    document = {"revision": 1, "providers": [{
        "id": NAME, "family": "inference", "routes": [{
            "name": NAME, "profile": NAME, "local_prefix": MOUNT, "websocket": False,
        }],
    }]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def record(self):
            with lock:
                requests.append((self.command, self.path))

        def authorized(self):
            return self.headers.get("Authorization") == f"Bearer {TOKEN}"

        def reply(self, content_type, data):
            try:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # Expected when the timed-out discovery client has disconnected.
                pass

        def do_GET(self):
            self.record()
            if self.path != DISCOVERY or not self.authorized():
                self.send_error(404)
                return
            release.wait()
            try:
                self.reply("application/json", json.dumps(document).encode())
            finally:
                discovery_replied.set()

        def do_POST(self):
            self.record()
            post_arrived.set()
            if self.path != CHAT or not self.authorized():
                self.send_error(404)
                return
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            chunks = [{"delta": {"role": "assistant", "content": ANSWER}, "finish_reason": None},
                      {"delta": {}, "finish_reason": "stop"}]
            data = "".join("data: " + json.dumps({
                "id": "chatcmpl-fixture", "object": "chat.completion.chunk", "model": MODEL,
                "choices": [{"index": 0, **chunk}],
            }) + "\n\n" for chunk in chunks)
            self.reply("text/event-stream", (data + "data: [DONE]\n\n").encode())

        def do_CONNECT(self):
            # Never forward fallback traffic to an external provider.
            self.record()
            self.send_error(403)

    with tempfile.TemporaryDirectory(prefix="a33-timeout-") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(temp)
        home = root / "home"
        bindir = root / "bin"
        home.mkdir()
        bindir.mkdir()
        executable = shutil.copy2(binary, bindir / "term-llm")
        url = f"http://127.0.0.1:{server.server_port}"
        config = root / "config.yaml"
        config.write_text(f"""default_provider: {NAME}
providers:
  {NAME}:
    type: {NAME}
    model: {MODEL}
    base_url: {url}/blocked-direct
proxy:
  url: {url}
  token: {TOKEN}
  providers: [{NAME}]
""", encoding="utf-8")
        env = {
            "HOME": str(home), "PATH": str(bindir), "TERM": "dumb", "NO_COLOR": "1",
            "TERM_LLM_CONFIG": str(config), "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
        }
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = url

        def ask():
            return subprocess.run(
                [executable, "ask", "--text", "--no-spinner", "--no-session",
                 "--tools=none", "--timeout=1500ms", "-p", f"{NAME}:{MODEL}", "hello"],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=8,
            )

        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            slow = ask()
            assert slow.returncode > 0 and not slow.stdout.strip(), "slow ask did not fail cleanly"
            assert any(word in slow.stderr.lower() for word in ("timeout", "timed out", "deadline")), (
                "missing deadline diagnostic"
            )
            assert requests == [("GET", DISCOVERY)], requests
            # Offer identical valid discovery only after the caller timed out.
            release.set()
            assert discovery_replied.wait(2), "late discovery response was not attempted"
            assert not post_arrived.wait(0.2), "timed-out inference submitted a late POST"
            assert requests == [("GET", DISCOVERY)], requests

            quick = ask()
            assert quick.returncode == 0 and quick.stdout.strip() == ANSWER, "quick control failed"
            assert requests == [("GET", DISCOVERY), ("GET", DISCOVERY), ("POST", CHAT)], requests
        finally:
            release.set()
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: SDK-free delegated discovery times out without a late POST; quick inference succeeds")
