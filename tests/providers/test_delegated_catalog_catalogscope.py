#!/usr/bin/env python3
"""ChatGPT catalog refresh is isolated by caller, even on the same mount.

Run: python3 -B tests/providers/test_delegated_catalog_catalogscope.py /absolute/path/to/term-llm
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/shared-codex/"
VERSION = "0.177.1"  # Pinned Go catalog protocol version, not an app version.
CATALOG = MOUNT + "models?client_version=" + VERSION
DIRECT = "/fixture/direct-trap"
LOCAL_ONLY = "fixture-local-only"
LOCAL_HEADER = "X-Fixture-Direct-Only"
TOKENS = ("sk-tlp-" + "a" * 64, "sk-tlp-" + "b" * 64)
DISCOVERY_DOC = {"revision": 1, "providers": [{
    "id": "chatgpt", "family": "inference", "routes": [{
        "name": "chatgpt", "profile": "chatgpt", "local_prefix": MOUNT, "websocket": True,
    }],
}]}


def model_ids(caller, fetch):
    return ["fixture-common", f"fixture-caller-{caller}-fetch-{fetch}"]


def wire_catalog(ids):
    return {"models": [{"slug": model} for model in ids]}


def check(binary, root):
    requests = []
    fetches = [0, 0]
    authorized = {f"Bearer {token}": caller for caller, token in enumerate(TOKENS)}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            values = self.headers.get_all("Authorization") or []
            caller = authorized.get(values[0]) if len(values) == 1 else None
            clean = (self.headers.get("Content-Length") in (None, "0")
                     and "Transfer-Encoding" not in self.headers
                     and "ChatGPT-Account-ID" not in self.headers
                     and LOCAL_HEADER not in self.headers)
            requests.append((self.command, self.path, caller, clean))
            status, doc = 404, {}
            if self.command == "GET":
                if self.path.startswith(DIRECT + "/"):
                    # Accidental direct dispatch would return observable local-only data.
                    status, doc = 200, wire_catalog([LOCAL_ONLY])
                elif caller is None or not clean:
                    status = 401
                elif self.path == DISCOVERY:
                    status, doc = 200, DISCOVERY_DOC
                elif self.path == CATALOG:
                    fetches[caller] += 1
                    status, doc = 200, wire_catalog(model_ids(caller, fetches[caller]))
            body = json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_CONNECT = respond

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        env = {"TERM": "dumb", "NO_COLOR": "1", "LANG": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "NO_PROXY": "127.0.0.1",
               "no_proxy": "127.0.0.1"}
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = url
        for key in ("HOME", "PATH", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                    "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
            directory = root / key
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        data = Path(env["XDG_DATA_HOME"]) / "term-llm"
        data.mkdir(mode=0o700)
        direct_cache = data / "chatgpt_models_cache_v2.json"
        direct_cache.touch(mode=0o600)
        seeded = json.dumps({"account_id": "fixture-direct-account", "client_version": VERSION,
                             "fetched_at": "2099-01-01T00:00:00Z", "models": [{"id": LOCAL_ONLY}]})
        direct_cache.write_text(seeded, encoding="utf-8")
        config = root / "fixture.yaml"
        config.touch(mode=0o600)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            for caller, fetch in ((0, 1), (1, 1), (0, 2), (1, 2)):
                config.write_text(f"""default_provider: chatgpt
providers:
  chatgpt:
    base_url: {url}{DIRECT}
    model: {LOCAL_ONLY}
    models: [{LOCAL_ONLY}]
    headers:
      {LOCAL_HEADER}: synthetic-fixture-value
proxy:
  url: {url}
  token: {TOKENS[caller]}
  providers: [chatgpt]
""", encoding="utf-8")
                start = len(requests)
                # The regular catalog command (without --refresh) must fetch every time.
                result = subprocess.run(
                    [binary, "--config", config, "models", "-p", "chatgpt", "--json"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=12, check=False,
                )
                assert not any(token in result.stdout + result.stderr for token in TOKENS), "token echoed"
                assert requests[start:] == [
                    ("GET", DISCOVERY, caller, True), ("GET", CATALOG, caller, True),
                ], f"caller {caller}, fetch {fetch}: wrong request/auth or unexpected traffic"
                assert result.returncode == 0 and not result.stderr, (
                    caller, fetch, result.returncode, "catalog command failed or emitted diagnostics",
                )
                try:
                    rows = json.loads(result.stdout)
                except ValueError:
                    raise AssertionError("catalog command did not print valid JSON") from None
                assert [row["id"] for row in rows] == model_ids(caller, fetch), (
                    caller, fetch, "wrong caller catalog or stale model IDs",
                )
        finally:
            server.shutdown()
            thread.join()
        assert direct_cache.read_text(encoding="utf-8") == seeded, "direct cache changed"
        assert set(root.rglob("chatgpt*model*.json")) == {direct_cache}, "catalog cache was written"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="blood-a34-catalogscope-") as directory:
        root = Path(directory)
        executable = root / "term-llm"
        shutil.copy2(sys.argv[1], executable)
        check(executable, root)
    print("OK: ChatGPT same-mount catalogs follow each caller without local cache or auth fallback")
