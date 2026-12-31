#!/usr/bin/env python3
"""Zen model refresh filters free models through the SDK-free proxy route."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


TOKEN = "synthetic-zen-fixture-token"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/zen-catalog/"
CATALOG = MOUNT + "models"
PAID = ["fixture/Zeta:trial", "fixture/alpha"]
FREE = ["Big-Pickle", "BIG_PICKLE", "fixture/beta-FrEe"]
MISSING = "fixture/absent"
LOCAL_ONLY = "fixture/local-only"
REMOTE_ONLY = "fixture/remote-only"


def check(binary):
    requests = []
    shared = [PAID[1], *FREE, MISSING, PAID[0]]
    discovery = {"revision": 1, "providers": [{
        "id": "zen", "family": "inference",
        "routes": [{"name": "zen", "profile": "zen", "local_prefix": MOUNT}],
        "config": {"allowed_models": [*shared, REMOTE_ONLY, "fixture/lowercase-only"]},
    }]}
    rows = [FREE[0], PAID[0], REMOTE_ONLY, FREE[1], PAID[1], LOCAL_ONLY,
            FREE[2], PAID[0], "fixture/Lowercase-Only"]
    replies = {DISCOVERY: discovery, CATALOG: {"data": [{"id": model} for model in rows]}}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            authorized = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            bodyless = self.headers.get("Content-Length") in (None, "0") and not self.headers.get(
                "Transfer-Encoding"
            )
            requests.append((self.command, self.path, authorized, bodyless))
            doc = replies.get(self.path) if self.command == "GET" and authorized and bodyless else None
            body = json.dumps(doc if doc is not None else {}).encode()
            self.send_response(200 if doc is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_OPTIONS = do_CONNECT = respond

    with tempfile.TemporaryDirectory(prefix="blood-a34-zenlist-") as temp, \
            HTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(temp)
        for name in ("bin", "home", "config", "data", "state", "cache", "tmp"):
            (root / name).mkdir()
        exe = root / "bin" / "term-llm"
        shutil.copy2(binary, exe)
        origin = f"http://127.0.0.1:{server.server_port}"
        env = {
            "PATH": str(exe.parent),
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "TMPDIR": str(root / "tmp"),
            "TERM": "dumb",
            "NO_COLOR": "1",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for proxy in ("http_proxy", "https_proxy", "all_proxy"):
            env[proxy] = env[proxy.upper()] = origin
        config = root / "fixture.yaml"
        local = [*shared, LOCAL_ONLY, "fixture/Lowercase-Only"]
        config.write_text(f"""default_provider: zen
providers:
  zen:
    base_url: {origin}/direct-trap
    model: {PAID[0]}
    allowed_models: {json.dumps(local)}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [zen]
""", encoding="utf-8")

        text = (f"Available models from zen:\n\n  {PAID[0]}\n  {PAID[1]}\n\n"
                "To use a model, add to your config:\n  providers:\n    zen:\n      model: <model-name>\n")
        expected_json = [dict(id=model, input_price=0, output_price=0) for model in PAID]
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            outputs = (([], text), (["--json"], json.dumps(expected_json, indent=2) + "\n"))
            for extra, expected in outputs:
                start = len(requests)
                proc = subprocess.run(
                    [str(exe), "--config", str(config), "models", "-p", "zen", "--refresh", *extra],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=5, check=False,
                )
                assert TOKEN not in proc.stdout + proc.stderr, "proxy token leaked"
                assert proc.returncode == 0 and not proc.stderr, (extra, proc.returncode, proc.stderr)
                assert requests[start:] == [
                    ("GET", DISCOVERY, True, True), ("GET", CATALOG, True, True),
                ], requests[start:]
                assert proc.stdout == expected, (extra, proc.stdout)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: SDK-free Zen refresh filters free models in text and JSON")
