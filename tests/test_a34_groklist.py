#!/usr/bin/env python3
"""Check native delegated Grok models with only a synthetic loopback peer."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/nested/grok/"
MODELS = MOUNT + "models"
TOKEN = "synthetic-grok-caller-token"
LOCAL_KEY = "synthetic-grok-direct-key"
STATUS_DETAIL = "synthetic-grok-private-status-detail"
CATALOG_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "term-llm",
    "X-Term-LLM-Proxy-App": "term-llm",
    "X-XAI-Token-Auth": "xai-grok-cli",
    "X-Grok-Client-Version": "1.0.13",
    "X-Grok-Client-Mode": "headless",
}


def check(source):
    shared = ["grok-fixture-alpha", "grok-fixture-zeta", "grok-fixture-chat-only",
              "grok-fixture-inactive-alias", "grok-fixture-unavailable"]
    alpha, zeta, chat_only, alias, _ = shared
    local_only, remote_only = "grok-fixture-local", "grok-fixture-remote"
    discovery = {"revision": 1, "providers": [{
        "id": "grok", "family": "inference",
        "routes": [{"name": "fixture-grok", "profile": "grok", "local_prefix": MOUNT,
                    "websocket": False}],
        "config": {"allowed_models": [*shared, remote_only]},
    }]}
    catalog = {"data": [
        {"id": alias, "model": zeta, "api_backend": "ReSpOnSeS"},
        {"id": remote_only, "api_backend": "responses"},
        {"id": chat_only, "api_backend": "chat_completions"},
        {"id": alpha, "api_backend": "responses"},
        {"id": local_only, "api_backend": "responses"},
        {"id": zeta, "api_backend": "responses"},
    ]}
    requests = []
    catalog_status = 200

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            # Only retain booleans for credentials and protocol headers.
            auth = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            bodyless = (self.headers.get("Content-Length") in (None, "0")
                        and "Transfer-Encoding" not in self.headers)
            no_local = not any(key in self.headers for key in (
                "X-UserId", "X-Fixture-Direct", "Cookie", "X-Api-Key", "Proxy-Authorization",
            ))
            if self.path == DISCOVERY:
                wire = not any(key in self.headers for key in CATALOG_HEADERS
                               if key not in ("Accept", "User-Agent"))
            elif self.path == MODELS:
                wire = all(self.headers.get_all(key) == [value]
                           for key, value in CATALOG_HEADERS.items())
            else:
                wire = False
            requests.append((self.command, self.path, auth, bodyless, no_local, wire))

            if self.command == "GET" and self.path == DISCOVERY:
                status, payload = 200, discovery
            elif self.command == "GET" and self.path == MODELS:
                status = catalog_status
                # Non-200 replies with usable data must not produce a model list.
                payload = catalog if status == 200 else {**catalog, "error": STATUS_DETAIL}
            else:
                status, payload = 404, {"error": "unexpected fixture request"}
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        do_GET = do_HEAD = do_POST = do_CONNECT = respond

    with tempfile.TemporaryDirectory(prefix="a34-groklist-") as temp, \
            HTTPServer(("127.0.0.1", 0), Peer) as server:
        root = Path(temp)
        env = {"TERM": "dumb", "NO_COLOR": "1", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for key in ("PATH", "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        binary = Path(env["PATH"]) / "term-llm"
        shutil.copy2(source, binary)  # No provider SDK helper in this directory or on PATH.
        origin = f"http://127.0.0.1:{server.server_port}"
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "config.yaml"
        config.write_text(f"""default_provider: grok
providers:
  grok:
    enabled: true
    model: {alpha}
    base_url: {origin}/blocked-direct
    api_key: {LOCAL_KEY}
    headers:
      X-Fixture-Direct: blocked-direct
    allowed_models: {json.dumps([*shared, local_only])}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [grok]
""", encoding="utf-8")
        config.chmod(0o600)

        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            for catalog_status in (200, 401):
                start = len(requests)
                result = subprocess.run(
                    [str(binary), "--config", str(config), "models", "-p", "grok", "--json"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=8,
                )
                assert requests[start:] == [
                    ("GET", DISCOVERY, True, True, True, True),
                    ("GET", MODELS, True, True, True, True),
                ], (catalog_status, "unexpected request count, path, or headers")
                assert all(value not in result.stdout + result.stderr
                           for value in (TOKEN, LOCAL_KEY, STATUS_DETAIL)), "private data echoed"
                if catalog_status == 200:
                    assert result.returncode == 0 and not result.stderr, "valid listing failed"
                    ids = [row["id"] for row in json.loads(result.stdout)]
                    assert ids == [zeta, alpha], "catalog filtering or ordering mismatch"
                else:
                    assert result.returncode != 0 and not result.stdout, "401 did not fail closed"
                    assert "401" in result.stderr, "missing HTTP status in failure"
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: SDK-free delegated Grok catalog honors policy and fails closed on HTTP 401")
