#!/usr/bin/env python3
"""List ChatGPT models through the native delegated wire without OAuth or an SDK helper."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


TOKEN = "sk-tlp-" + "a1" * 32
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/team/codex"
MODEL_REQUEST = MOUNT + "/models?client_version=0.177.1"
VISIBLE, HIDDEN, LEGACY = "gpt-6.2-sol", "fixture-hidden", "fixture-legacy"
EXPECTED = (VISIBLE, HIDDEN, LEGACY)
LOCAL_ONLY = "fixture-local-only"
PROXY_ONLY = "fixture-proxy-only"
CONFIGURED = "fixture-configured-but-absent"
SECONDARY_ID = "fixture-slug-must-win"


def check(binary, root):
    executable = Path(shutil.copy2(binary, root / "term-llm"))
    env = {"TERM": "dumb", "NO_COLOR": "1", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, name in (("HOME", "home"), ("PATH", "empty-path"), ("TMPDIR", "tmp"),
                      ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"),
                      ("XDG_CACHE_HOME", "cache"), ("XDG_STATE_HOME", "state"),
                      ("XDG_RUNTIME_DIR", "runtime")):
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    requests = []
    discovery = {"revision": 1, "providers": [{
        "id": "chatgpt", "family": "inference",
        "routes": [{"name": "codex-fixture", "profile": "chatgpt",
                    "local_prefix": MOUNT + "/", "websocket": True}],
        "config": {"allowed_models": [*EXPECTED, "gpt-6.2-sol-medium", PROXY_ONLY, CONFIGURED, SECONDARY_ID]},
    }]}
    catalog = {"models": [
        {"slug": VISIBLE, "id": SECONDARY_ID, "visibility": "list"},
        {"slug": LOCAL_ONLY},
        {"slug": "gpt-6.2-sol-medium"},  # inference-only effort expansion must not widen raw catalog policy
        {"slug": HIDDEN, "visibility": "hide"},
        {"slug": PROXY_ONLY},
        {"id": LEGACY},
        {"slug": VISIBLE},
    ]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            requests.append((self.command, self.path))
            if (self.headers.get_all("Authorization") != [f"Bearer {TOKEN}"]
                    or self.headers.get_all("ChatGPT-Account-ID") is not None):
                status, payload = 401, {}
            elif self.command == "GET" and self.path == DISCOVERY:
                status, payload = 200, discovery
            elif (self.command == "GET" and self.path == MODEL_REQUEST
                  and self.headers.get_all("Originator") == ["term-llm"]):
                status, payload = 200, catalog
            else:
                status, payload = 404, {}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_CONNECT = respond

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        # Reject attempts to tunnel via the environment; the configured direct
        # endpoint is also local and deliberately does not serve a catalog.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = url
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "fixture.yaml"
        config.touch(mode=0o600)
        config.write_text(f"""default_provider: chatgpt
providers:
  chatgpt:
    type: chatgpt
    model: {CONFIGURED}
    base_url: '{url}/blocked-direct'
    allowed_models: [{', '.join((*reversed(EXPECTED), LOCAL_ONLY, CONFIGURED, SECONDARY_ID))}]
proxy:
  url: '{url}'
  token: '{TOKEN}'
  providers: [chatgpt]
sessions:
  enabled: false
""", encoding="utf-8")
        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            result = subprocess.run(
                [executable, "--config", config, "models", "--provider", "chatgpt", "--refresh", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
            assert TOKEN.encode() not in result.stdout + result.stderr, "proxy token echoed"
            assert requests == [("GET", DISCOVERY), ("GET", MODEL_REQUEST)], "wrong request trace"
            assert result.returncode == 0, ("delegated listing failed", result.returncode)
            ids = [row["id"] for row in json.loads(result.stdout)]
            assert ids == list(EXPECTED), "wrong delegated model IDs or order"
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="blood-a34-gptlist-") as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print("OK: native delegated ChatGPT catalog retains hidden IDs and honors both allowlists")
