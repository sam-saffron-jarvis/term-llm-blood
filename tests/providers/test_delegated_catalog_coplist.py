#!/usr/bin/env python3
"""Exercise the SDK-free Copilot catalog with a synthetic loopback proxy."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/work-copilot/"
MODELS = MOUNT + "models"
DIRECT = "/direct-trap/models"
TOKEN = "synthetic-copilot-caller-token"
ERROR_DETAIL = "synthetic-upstream-detail"
EXPECTED = ["grok-fixture", "claude-fixture", "gpt-legacy-fixture"]
UNAVAILABLE = "configured-but-unavailable"
LOCAL_ONLY = "local-only-fixture"
REMOTE_ONLY = "remote-only-fixture"
DATA = [
    {"id": "grok-fixture", "model_picker_enabled": False},
    {"id": "grok-fixture", "vendor": "xAI", "model_picker_enabled": True,
     "capabilities": {"type": "chat"}, "supported_endpoints": ["/responses"]},
    {"id": "embedding-fixture", "capabilities": {"type": "embeddings"}},
    {"id": REMOTE_ONLY},
    {"id": "claude-fixture", "vendor": "Anthropic", "capabilities": {"type": "chat"},
     "supported_endpoints": ["/chat/completions", "/v1/messages"]},
    {"id": "hidden-fixture", "model_picker_enabled": False},
    {"id": "disabled-fixture", "model_picker_enabled": True, "policy": {"state": "disabled"}},
    {"id": LOCAL_ONLY},
    {"id": "gpt-legacy-fixture", "vendor": "OpenAI"},
    {"id": "GROK-FIXTURE"},
    {"id": "grok-fixture"},
]
COMMON_RULES = sorted({row["id"] for row in DATA} - {LOCAL_ONLY, REMOTE_ONLY, "GROK-FIXTURE"})
COMMON_RULES.append(UNAVAILABLE)


def check(binary):
    requests = []
    status = 200

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self):
            auth_ok = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            bodyless = self.headers.get("Content-Length") in (None, "0") and not self.headers.get(
                "Transfer-Encoding"
            )
            requests.append((self.command, self.path, auth_ok, bodyless))
            code, payload = 404, {}
            if self.path == DIRECT:
                # A direct fallback would itself be able to return an admitted ID.
                code, payload = 200, {"data": [{"id": EXPECTED[0]}]}
            elif self.command == "GET" and auth_ok and bodyless:
                if self.path == DISCOVERY:
                    code, payload = 200, {"revision": 1, "providers": [{
                        "id": "copilot", "family": "inference",
                        "routes": [{"name": "work-copilot", "profile": "copilot",
                                    "local_prefix": MOUNT, "websocket": False}],
                        "config": {"allowed_models": COMMON_RULES + [REMOTE_ONLY, "GROK-FIXTURE"]},
                    }]}
                elif (self.path == MODELS and self.headers.get_all("Accept") == ["application/json"]
                      and self.headers.get_all("Copilot-Integration-Id") == ["vscode-chat"]):
                    code, payload = status, {"data": DATA}
                    if status != 200:
                        payload["error"] = f"{ERROR_DETAIL} {TOKEN}"
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        do_GET = do_POST = do_HEAD = do_CONNECT = respond

    with tempfile.TemporaryDirectory(prefix="blood-a34-coplist-") as temp, \
            HTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(temp)
        for directory in ("bin", "home", "config", "cache", "data", "state", "tmp"):
            (root / directory).mkdir()
        exe = root / "bin" / "term-llm"
        shutil.copy2(binary, exe)
        origin = f"http://127.0.0.1:{server.server_port}"
        env = dict(HOME=str(root / "home"), PATH=str(exe.parent), TERM="dumb", NO_COLOR="1",
                   XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"),
                   XDG_DATA_HOME=str(root / "data"), XDG_STATE_HOME=str(root / "state"),
                   TMPDIR=str(root / "tmp"), TERM_LLM_SKIP_UPDATE_CHECK="1")
        for scheme in ("http_proxy", "https_proxy", "all_proxy"):
            env[scheme] = env[scheme.upper()] = origin
        config = root / "fixture.yaml"
        config.touch(mode=0o600)
        config.write_text(f"""default_provider: copilot
providers:
  copilot:
    model: {UNAVAILABLE}
    base_url: {origin}/direct-trap
    allowed_models: {json.dumps(COMMON_RULES + [LOCAL_ONLY])}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [copilot]
""", encoding="utf-8")

        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            for status in (200, 201, 401, 503):
                requests.clear()
                proc = subprocess.run(
                    [exe, "--config", config, "models", "-p", "copilot", "--refresh", "--json"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=8, check=False,
                )
                assert requests == [("GET", DISCOVERY, True, True), ("GET", MODELS, True, True)], (
                    status, "unexpected request trace")
                output = proc.stdout + proc.stderr
                assert TOKEN not in output and ERROR_DETAIL not in output, (status, "leaked proxy detail")
                if status == 200:
                    assert proc.returncode == 0 and not proc.stderr, (status, proc.returncode)
                    assert [row["id"] for row in json.loads(proc.stdout)] == EXPECTED, "wrong model IDs"
                else:
                    assert proc.returncode != 0 and not proc.stdout and proc.stderr.strip(), (
                        status, "non-200 catalog did not fail closed")
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: delegated Copilot model filtering, policy intersection, and non-200 rejection")
