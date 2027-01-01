#!/usr/bin/env python3
"""Check native NEAR AI catalog wire and chat filtering against loopback only."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


NAME = "nearai"
TOKEN = "synthetic-near-proxy-token-1234"
DIRECT_KEY = "synthetic-near-direct-key-1234"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/team-near/"
CATALOG = MOUNT + "model/list"
ZETA = "fixture/Zeta"
ALPHA = "fixture/alpha"
ABSENT = "fixture/not-in-catalog"
LOCAL_ONLY = "fixture/local-only"
REMOTE_ONLY = "fixture/remote-only"
CASE_MISMATCH = "fixture/case-sensitive"


def model(id_, *, inputs=(), outputs=()):
    return {
        "modelId": id_,
        "metadata": {"architecture": {"inputModalities": inputs, "outputModalities": outputs}},
    }


def check(binary):
    rejected = [
        model("fixture/Privacy-Filter-v2", outputs=["text"]),
        model("fixture/Reranker", outputs=["text"]),
        model("fixture/audio-input", inputs=[" AuDiO "], outputs=["text"]),
        model("fixture/embedding-output", outputs=["text", " EmBeDdInG "]),
        model("fixture/image-output", outputs=["text", " ImAgE "]),
        model("fixture/score-output", outputs=["text", " ScOrE "]),
        model("fixture/audio-only-output", outputs=["audio"]),
    ]
    common = [ALPHA, ZETA, ABSENT, *(row["modelId"] for row in rejected)]
    discovery = {"revision": 1, "providers": [{
        "id": NAME, "family": "inference",
        "routes": [{"name": NAME, "profile": NAME, "local_prefix": MOUNT, "websocket": False}],
        "config": {"allowed_models": [*common, REMOTE_ONLY, CASE_MISMATCH]},
    }]}
    catalog = {"models": [
        model(REMOTE_ONLY), model(f" {ZETA} ", inputs=["image"], outputs=[" TeXt ", "audio"]),
        *rejected, model(LOCAL_ONLY), model(CASE_MISMATCH), {"modelId": ALPHA}, model(ZETA),
        {"id": ABSENT},  # OpenAI-style IDs must not substitute for modelId.
    ]}
    requests = []
    catalog_status = 200

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            bearer = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            bodyless = (self.headers.get("Content-Length") in (None, "0")
                        and self.headers.get("Transfer-Encoding") is None)
            requests.append((self.command, self.path, bearer, bodyless))
            status, payload = 404, {"error": "unexpected fixture request"}
            if self.command == "GET" and bearer and bodyless:
                if self.path == DISCOVERY:
                    status, payload = 200, discovery
                elif self.path == CATALOG:
                    status = catalog_status
                    payload = catalog if status == 200 else {"error": "synthetic catalog failure"}
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        do_GET = do_POST = do_HEAD = do_CONNECT = respond

    with tempfile.TemporaryDirectory(prefix="blood-a34-nearlist-") as tmp, \
            HTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(tmp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        exe = Path(shutil.copy2(binary, bin_dir / "term-llm"))
        env = {"PATH": str(bin_dir), "TERM": "dumb", "NO_COLOR": "1",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                          ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                          ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "runtime"),
                          ("TMPDIR", "tmp")):
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        origin = f"http://127.0.0.1:{server.server_port}"
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "fixture.yaml"
        local = [*common, LOCAL_ONLY, CASE_MISMATCH.upper()]
        config.touch(mode=0o600)
        config.write_text(f"""default_provider: {NAME}
providers:
  {NAME}:
    model: {ABSENT}
    allowed_models: {json.dumps(local)}
    base_url: {origin}/direct-trap
    api_key: {DIRECT_KEY}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [{NAME}]
""", encoding="utf-8")

        def listing():
            requests.clear()
            result = subprocess.run(
                [exe, "--config", config, "models", "-p", NAME, "--refresh", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
            assert requests == [("GET", DISCOVERY, True, True), ("GET", CATALOG, True, True)], (
                "expected exactly one authenticated, bodyless discovery and NEAR model/list GET"
            )
            assert not any(s.encode() in result.stdout + result.stderr for s in (TOKEN, DIRECT_KEY)), (
                "fixture credential echoed"
            )
            return result

        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            result = listing()
            assert result.returncode == 0 and not result.stderr, "NEAR catalog lookup failed"
            assert [row["id"] for row in json.loads(result.stdout)] == [ZETA, ALPHA], (
                "unexpected NEAR chat model selection/order"
            )
            catalog_status = 503
            result = listing()
            assert result.returncode != 0 and not result.stdout and result.stderr.strip(), (
                "failed NEAR catalog published output or returned success"
            )
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: delegated NEAR model/list wire, chat filtering, exact policies, and no fallback")
