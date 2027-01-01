#!/usr/bin/env python3
"""SDK-free OpenRouter refresh through a private synthetic proxy.

Run with: python3 -B tests/providers/test_delegated_models.py /absolute/path/to/term-llm
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

NAME = "openrouter"
TOKEN = "synthetic-fixture-token-1234"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = f"/fixture/{NAME}/"
CATALOG = MOUNT + "models"
ZETA = "fixture/zeta:trial"
ALPHA = "fixture/alpha"
LOCAL_ONLY = "fixture/local-only"
REMOTE_ONLY = "fixture/remote-only"
NEITHER = "fixture/neither"


def check(binary):
    requests = []
    replies = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            pass

        def respond(self):
            authorized = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            bodyless = self.headers.get("Content-Length") in (None, "0") and not self.headers.get(
                "Transfer-Encoding"
            )
            requests.append((self.command, self.path, authorized, bodyless))
            doc = replies.get(self.path) if self.command == "GET" and authorized and bodyless else None
            body = json.dumps(doc if doc is not None else {"error": "unexpected request"}).encode()
            self.send_response(200 if doc is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_OPTIONS = do_CONNECT = respond
        do_PUT = do_DELETE = do_PATCH = do_TRACE = respond

    with tempfile.TemporaryDirectory(prefix="blood-a33-models-") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(temp)
        for name in ("bin", "home", "config", "data", "state", "cache", "tmp"):
            (root / name).mkdir()
        exe = root / "bin" / "term-llm"
        shutil.copy2(binary, exe)
        # Neither PATH nor the executable's sibling directory contains the SDK.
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
        origin = f"http://127.0.0.1:{server.server_port}"
        for proxy in ("http_proxy", "https_proxy", "all_proxy"):
            env[proxy] = env[proxy.upper()] = origin
        config = root / "fixture.yaml"
        config.write_text(f"""default_provider: {NAME}
providers:
  {NAME}:
    base_url: {origin}/direct-trap
    model: {ZETA}
    allowed_models: {json.dumps([ALPHA, LOCAL_ONLY, ZETA])}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [{NAME}]
""", encoding="utf-8")
        catalog = {
            "object": "list",
            "data": [
                {"id": model, "name": "Fixture metadata", "pricing": {"prompt": "0.01"}}
                for model in (REMOTE_ONLY, ZETA, LOCAL_ONLY, NEITHER, ALPHA, ZETA)
            ],
        }
        replies[CATALOG] = catalog

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for revision, (remote_allowed, expected_ids) in enumerate((
                ([ALPHA, REMOTE_ONLY, ZETA], [ZETA, ALPHA]),
                ([REMOTE_ONLY], []),
            ), start=1):
                replies[DISCOVERY] = {
                    "revision": revision,
                    "providers": [{
                        "id": NAME,
                        "family": "inference",
                        "routes": [{
                            "name": NAME, "profile": NAME, "local_prefix": MOUNT, "websocket": False,
                        }],
                        "config": {"allowed_models": remote_allowed},
                    }],
                }
                start = len(requests)
                proc = subprocess.run(
                    [str(exe), "--config", str(config), "models", "-p", NAME, "--refresh", "--json"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=20, check=False,
                )
                assert TOKEN not in proc.stdout + proc.stderr, "proxy token leaked"
                assert proc.returncode == 0 and not proc.stderr, (revision, proc.returncode, proc.stderr)
                assert requests[start:] == [
                    ("GET", DISCOVERY, True, True), ("GET", CATALOG, True, True),
                ], requests[start:]
                # The earlier SDK path formatted IDs only, with zero prices, in catalog order.
                expected = [dict(id=model, input_price=0, output_price=0) for model in expected_ids]
                assert proc.stdout == json.dumps(expected, indent=2) + "\n", (revision, proc.stdout)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: SDK-free OpenRouter refresh intersects policy and preserves models JSON")
