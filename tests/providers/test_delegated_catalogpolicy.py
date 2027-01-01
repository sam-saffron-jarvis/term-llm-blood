#!/usr/bin/env python3
"""Catalog and inference policy, using only a loopback proxy and direct trap."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


NAME = "openrouter"
ADMITTED = "fixture/admitted"
LOCAL = "fixture/local-only"
DENIED = "fixture/denied"
TOKEN = "synthetic-fixture-token-1234"
DIRECT_KEY = "synthetic-direct-trap-key-1234"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = f"/fixture/{NAME}"
MODELS = MOUNT + "/models"
CHAT = MOUNT + "/chat/completions"
REPLY = "catalog policy admitted"


class Fixture(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests = []
        self.model_requests = []
        self.failed_path = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, payload, content_type="application/json"):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.requests.append(("GET", self.path))
        if self.path == "/direct/models":
            # A direct fallback would actually succeed, making it observable.
            self.reply(200, {"data": [{"id": ADMITTED}]})
        elif self.headers.get_all("Authorization") != [f"Bearer {TOKEN}"]:
            self.reply(401, {})
        elif self.path == self.server.failed_path:
            self.reply(503, {"error": "synthetic proxy unavailable"})
        elif self.path == DISCOVERY:
            self.reply(200, {"revision": 1, "providers": [{
                "id": NAME, "family": "inference", "routes": [{
                    "name": NAME, "profile": NAME, "local_prefix": MOUNT + "/",
                    "websocket": False,
                }],
            }]})
        elif self.path == MODELS:
            self.reply(200, {"data": [{"id": ADMITTED}, {"id": DENIED}]})
        else:
            self.reply(404, {})

    def do_POST(self):
        self.server.requests.append(("POST", self.path))
        if self.path != CHAT:
            self.reply(404, {})
            return
        if self.headers.get_all("Authorization") != [f"Bearer {TOKEN}"]:
            self.reply(401, {})
            return
        try:
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.server.model_requests.append(request["model"])
        except (KeyError, TypeError, ValueError):
            self.reply(400, {})
            return
        events = [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": REPLY},
                          "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        sse = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        self.reply(200, (sse + "data: [DONE]\n\n").encode(), "text/event-stream")


def check(binary, root, server):
    exe = Path(shutil.copy2(binary, root / "term-llm"))
    config = root / "fixture.yaml"
    config.touch(mode=0o600)
    empty_path = root / "empty-path"
    empty_path.mkdir()
    env = dict(HOME=str(root), PATH=str(empty_path), XDG_CONFIG_HOME=str(root / "config"),
               XDG_DATA_HOME=str(root / "data"), XDG_CACHE_HOME=str(root / "cache"),
               TERM_LLM_SKIP_UPDATE_CHECK="1", TERM="dumb", LC_ALL="C.UTF-8")
    url = f"http://127.0.0.1:{server.server_port}"

    def configure(enabled):
        config.write_text(f'''default_provider: {NAME}
providers:
  {NAME}:
    enabled: {str(enabled).lower()}
    model: {ADMITTED}
    models: [{ADMITTED}, {LOCAL}, {DENIED}]
    allowed_models: [{ADMITTED}, {LOCAL}]
    base_url: {url}/direct
    api_key: {DIRECT_KEY}
proxy:
  url: {url}
  token: {TOKEN}
  providers: [{NAME}]
sessions:
  enabled: false
''', encoding="utf-8")

    def run(*args, paths=(), error=None):
        server.requests.clear()
        result = subprocess.run([exe, "--config", config, *args], cwd=root, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        output = result.stdout + result.stderr
        assert all(secret.encode() not in output for secret in (TOKEN, DIRECT_KEY)), "secret echoed"
        assert server.requests == list(paths), (args, server.requests)
        if error is not None:
            assert result.returncode != 0 and not result.stdout, (args, result.returncode)
            assert result.stderr.strip() and error in result.stderr.lower(), (args, "wrong diagnostic")
        else:
            assert result.returncode == 0, (args, result.returncode, result.stderr[:240])
        return result.stdout

    def ask(model):
        return ("ask", "--text", "--no-spinner", "--no-search", "--tools", "none",
                "-p", f"{NAME}:{model}", "hello")

    models = ("models", "-p", NAME, "--json")
    discovered = ("GET", DISCOVERY)
    fetched = ("GET", MODELS)

    configure(False)
    run(*ask(ADMITTED), error=b"disabled")
    run(*models, error=b"disabled")
    configure(True)
    run(*ask(DENIED), error=b"allowed_models")

    stale = json.loads(run(*models, "--stale"))
    assert sorted(row["id"] for row in stale) == sorted((ADMITTED, LOCAL))
    for failed_path, paths in [(DISCOVERY, (discovered,)), (MODELS, (discovered, fetched))]:
        server.failed_path = failed_path
        run(*models, "--refresh", paths=paths, error=b"")
    server.failed_path = None
    live = json.loads(run(*models, "--refresh", paths=(discovered, fetched)))
    assert [row["id"] for row in live] == [ADMITTED]

    result = run(*ask(ADMITTED), paths=(discovered, ("POST", CHAT)))
    assert result.strip() == REPLY.encode(), "missing admitted reply"
    assert server.model_requests == [ADMITTED], "wrong submitted model"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="blood-a33-catalogpolicy-") as tmp, Fixture() as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            check(binary, Path(tmp), server)
        finally:
            server.shutdown()
            worker.join()
    print("OK: delegated catalog stale/refresh, no direct fallback, and pretraffic local policy")
