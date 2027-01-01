#!/usr/bin/env python3
"""SDK-free Anthropic catalog pagination via a private loopback proxy.

Run: python3 -B tests/providers/test_delegated_catalog_antpages.py /absolute/path/to/term-llm
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

NAME = "anthropic"
TOKEN = "synthetic-pagination-proxy-token"
DIRECT_KEY = "synthetic-pagination-direct-key"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/anthropic/"
FIRST = MOUNT + "v1/models?limit=1000"
CURSOR = "claude-fixture/next:1"
SECOND = FIRST + "&after_id=claude-fixture%2Fnext%3A1"
ZETA, ALPHA = "claude-fixture-zeta", "claude-fixture-alpha"
LOCAL_ONLY, REMOTE_ONLY = "claude-fixture-local", "claude-fixture-remote"
ABSENT = "claude-fixture-not-in-catalog"


def page(ids, *, has_more=False, **fields):
    return {
        "data": [{"id": model, "type": "model", "display_name": "Synthetic model"} for model in ids],
        "has_more": has_more,
        **fields,
    }


def check(source):
    requests = []
    replies = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self):
            bodyless = self.headers.get("Content-Length") in (None, "0") and not self.headers.get(
                "Transfer-Encoding"
            )
            if self.path == DISCOVERY:
                authorized = (self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
                              and not self.headers.get_all("x-api-key"))
            else:
                authorized = (self.headers.get_all("x-api-key") == [TOKEN]
                              and not self.headers.get_all("Authorization")
                              and self.headers.get_all("anthropic-version") == ["2023-06-01"])
            requests.append((self.command, self.path, bool(authorized), bodyless))
            doc = replies.get(self.path) if self.command == "GET" and authorized and bodyless else None
            if self.command == "GET" and self.path.startswith("/direct-trap/"):
                # Make an accidental direct fallback observable even if it recovers.
                doc = page([ABSENT])
            raw = json.dumps(doc if doc is not None else {}).encode()
            self.send_response(200 if doc is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        do_GET = do_HEAD = do_POST = do_OPTIONS = do_CONNECT = respond
        do_PUT = do_DELETE = do_PATCH = do_TRACE = respond

    with tempfile.TemporaryDirectory(prefix="blood-a34-antpages-") as temp, \
            HTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(temp)
        dirs = {name: root / name for name in ("bin", "home", "conf", "data", "cache", "state", "tmp")}
        for directory in dirs.values():
            directory.mkdir()
        executable = dirs["bin"] / "term-llm"
        shutil.copy2(source, executable)  # No SDK sibling and no helpers on PATH.
        origin = f"http://127.0.0.1:{server.server_port}"
        env = dict(PATH=str(dirs["bin"]), HOME=str(dirs["home"]), TMPDIR=str(dirs["tmp"]),
                   XDG_CONFIG_HOME=str(dirs["conf"]), XDG_DATA_HOME=str(dirs["data"]),
                   XDG_CACHE_HOME=str(dirs["cache"]), XDG_STATE_HOME=str(dirs["state"]),
                   NO_COLOR="1", TERM="dumb", LC_ALL="C.UTF-8", TERM_LLM_SKIP_UPDATE_CHECK="1")
        for key in ("http_proxy", "https_proxy", "all_proxy"):
            env[key] = env[key.upper()] = origin
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "fixture.yaml"
        config.write_text(f"""default_provider: {NAME}
providers:
  {NAME}:
    type: {NAME}
    model: {ABSENT}
    models: [{ABSENT}]
    allowed_models: [{ALPHA}, {ABSENT}, {LOCAL_ONLY}, {ZETA}]
    base_url: {origin}/direct-trap
    api_key: {DIRECT_KEY}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [{NAME}]
""", encoding="utf-8")
        config.chmod(0o600)

        def run(case, first, second, expected, remote):
            replies.clear()
            replies.update({DISCOVERY: {"revision": 1, "providers": [{
                "id": NAME, "family": "inference",
                "routes": [{"name": NAME, "profile": NAME, "local_prefix": MOUNT, "websocket": False}],
                "config": {"allowed_models": remote},
            }]}, FIRST: first})
            if second is not None:
                replies[SECOND] = second
            requests.clear()
            result = subprocess.run(
                [str(executable), "--config", str(config), "models", "-p", NAME, "--refresh", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=8, check=False,
            )
            assert all(value not in result.stdout + result.stderr for value in (TOKEN, DIRECT_KEY)), (
                f"{case}: credential leaked"
            )
            paths = [DISCOVERY, FIRST] + ([SECOND] if second is not None else [])
            assert requests == [("GET", path, True, True) for path in paths], (
                f"{case}: unexpected method, path, auth, body or extra dispatch"
            )
            if expected is None:
                assert result.returncode != 0 and result.stderr and not result.stdout, (
                    f"{case}: invalid pagination succeeded or published partial output"
                )
            else:
                assert result.returncode == 0 and not result.stderr, f"{case}: refresh failed"
                rows = json.loads(result.stdout)
                assert isinstance(rows, list) and [row["id"] for row in rows] == expected, (
                    f"{case}: wrong catalog order, policy intersection or deduplication"
                )

        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            # last_id is not admitted by either policy; it must still drive the next request.
            first = page([LOCAL_ONLY, ZETA, ZETA.upper(), ZETA, CURSOR], has_more=True, last_id=CURSOR)
            second = page([REMOTE_ONLY, ZETA, ALPHA, ALPHA], last_id=ALPHA)
            remote = [ALPHA, ABSENT, REMOTE_ONLY, ZETA]
            run("two pages", first, second, [ZETA, ALPHA], remote)
            run("disjoint policies", first, second, [], [REMOTE_ONLY])
            run("repeated cursor", first, page([ALPHA], has_more=True, last_id=CURSOR), None, remote)
            run("missing cursor", page([ZETA], has_more=True), None, None, remote)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: SDK-free Anthropic pagination preserves order and exact model restrictions")
