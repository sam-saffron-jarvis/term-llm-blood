#!/usr/bin/env python3
"""SDK-free ChatGPT catalog denials and offline stale listing (loopback only)."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread


TOKEN = "synthetic-chatgpt-proxy-token"
DIRECT_KEY = "synthetic-chatgpt-direct-key"
BODY_MARKER = "synthetic-private-catalog-diagnostic"
LOCAL_MODEL = "fixture-configured-model"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/delegated/codex"
CATALOG = MOUNT + "/models?client_version=0.177.1"


def check(binary, root, case, expected):
    work = root / case
    work.mkdir(mode=0o700)
    config = work / "config.yaml"
    config.touch(mode=0o600)
    requests = []
    if case == "wrong-profile":
        # Usage/dictation and embeddings are legitimate siblings, not catalogs.
        profiles = ["chatgpt-backend", "chatgpt-openai"]
    else:
        profiles = ["chatgpt"]
    routes = [dict(name=profile, profile=profile,
                   local_prefix=MOUNT + "/" if profile == "chatgpt" else f"/fixture/{profile}/",
                   websocket=profile != "chatgpt-backend") for profile in profiles]
    discovery = {"revision": 1, "fixture_marker": BODY_MARKER, "providers": [
        {"id": "chatgpt", "family": "inference", "routes": routes},
    ]}

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def respond(self):
            kind = {DISCOVERY: "discovery", CATALOG: "catalog"}.get(self.path, "unexpected")
            auth = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            requests.append((self.command, kind, auth))
            if self.command != "GET":
                status, payload = 405, {}
            elif kind in ("discovery", "catalog") and not auth:
                status, payload = 401, {}
            elif kind == "discovery":
                status, payload = 200, discovery
            elif kind == "catalog":
                status, payload = 403, {"error": BODY_MARKER}
            elif self.path.startswith("/fixture/"):
                # Make any sibling-profile or direct fallback observable.
                status, payload = 200, {"models": [{"slug": "fixture-fallback-model"}]}
            else:
                status, payload = 404, {}
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except ConnectionError:
                    pass

        do_GET = do_POST = do_HEAD = do_CONNECT = do_PUT = do_PATCH = do_DELETE = respond

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        enabled = "false" if case == "disabled" else "true"
        config.write_text(f"""default_provider: chatgpt
providers:
  chatgpt:
    type: chatgpt
    enabled: {enabled}
    model: {LOCAL_MODEL}
    api_key: {DIRECT_KEY}
    base_url: '{origin}/fixture/direct'
proxy:
  url: '{origin}'
  token: '{TOKEN}'
  providers: [chatgpt]
""", encoding="utf-8")
        env = {"PATH": str(binary.parent), "TERM": "dumb", "NO_COLOR": "1",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "NO_PROXY": "127.0.0.1",
               "no_proxy": "127.0.0.1"}
        for key in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
            directory = work / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        args = [str(binary), "--config", str(config), "models", "--provider", "chatgpt", "--json"]
        args.append("--stale" if case == "stale" else "--refresh")
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            result = subprocess.run(args, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=10)
        finally:
            server.shutdown()
            thread.join()

    for value in (TOKEN, DIRECT_KEY, BODY_MARKER):
        assert value.encode() not in result.stdout + result.stderr, (case, "unredacted diagnostic")
    assert requests == expected, (case, "unexpected request trace", requests)
    if case == "stale" and result.returncode == 0:
        # Blood can list configured IDs offline; Go rejects --stale for ChatGPT.
        try:
            ids = [row["id"] for row in json.loads(result.stdout)]
        except (ValueError, TypeError, KeyError):
            raise AssertionError("stale: invalid model list") from None
        assert ids == [LOCAL_MODEL], "stale: expected only the offline configured ID"
    else:
        assert result.returncode > 0 and not result.stdout and result.stderr.strip(), (
            case, "expected graceful stderr-only failure", result.returncode)


def main(source):
    discovered = ("GET", "discovery", True)
    with tempfile.TemporaryDirectory(prefix="blood-a34-gptdeny-") as temp:
        root = Path(temp)
        binary = root / "bin" / "term-llm"
        binary.parent.mkdir(mode=0o700)
        shutil.copy2(source, binary)  # No provider SDK helper alongside the executable.
        check(binary, root, "wrong-profile", [discovered])
        check(binary, root, "disabled", [])
        check(binary, root, "denied", [discovered, ("GET", "catalog", True)])
        check(binary, root, "stale", [])
    print("OK: delegated ChatGPT catalog rejects wrong profile and denial; stale stays offline")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]).resolve(strict=True))
