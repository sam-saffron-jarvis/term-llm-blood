#!/usr/bin/env python3
"""Exercise two native delegated Gemini catalog pages on loopback only."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/gemini"
MODELS = MOUNT + "/models"
NEXT = MODELS + "?pageToken=a%2Bb%2Fc%3D"
TOKEN = "synthetic-gemini-catalog-token"
DIRECT_KEY = "synthetic-gemini-direct-key"
EXPECTED = ("gemini-fixture-zeta", "gemini-fixture-mu", "gemini-fixture-alpha")
LOCAL_ONLY = "gemini-fixture-local"
PROXY_ONLY = "gemini-fixture-proxy"
ABSENT = "gemini-fixture-absent"
EMBED = "gemini-fixture-embed"
NO_METHODS = "gemini-fixture-missing-methods"
WRONG_CASE = "gemini-fixture-wrong-case"
LYRIA = "lyria-3.5"
SHARED = (ABSENT, EXPECTED[2], EXPECTED[1], EXPECTED[0], EMBED, NO_METHODS, WRONG_CASE, LYRIA)


def model(id_, *methods, **metadata):
    return {"name": f"models/{id_}", "supportedGenerationMethods": list(methods), **metadata}


PAGES = {
    MODELS: {
        "models": [
            model(EXPECTED[0], "countTokens", "generateContent", displayName="Fixture Zeta",
                  inputTokenLimit=1000, outputTokenLimit=50),
            model(EMBED, "embedContent"),
            model(LOCAL_ONLY, "generateContent"),
            model(EXPECTED[1], "generateContent"),
            model(EXPECTED[0], "generateContent"),
            model(LYRIA, "generateContent"),
        ],
        "nextPageToken": "a+b/c=",
    },
    NEXT: {"models": [
        model(EXPECTED[0], "generateContent"),
        {"name": f"models/{NO_METHODS}"},
        model(WRONG_CASE, "GenerateContent"),
        model(PROXY_ONLY, "generateContent"),
        model(EXPECTED[2], "generateContent"),
        model(EXPECTED[1], "generateContent"),
    ]},
}


def check(source):
    requests = []
    discovery = {"revision": 1, "providers": [{
        "id": "gemini", "family": "inference", "routes": [{
            "name": "gemini", "profile": "gemini", "local_prefix": MOUNT + "/",
            "websocket": False,
        }], "config": {"allowed_models": [*SHARED, PROXY_ONLY]},
    }]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            requests.append((self.command, self.path))
            status, payload = 404, {"error": "unexpected fixture request"}
            bearer = self.headers.get_all("Authorization")
            gemini_key = self.headers.get_all("X-Goog-Api-Key")
            if self.command == "GET" and self.path == DISCOVERY:
                status, payload = ((200, discovery) if bearer == [f"Bearer {TOKEN}"]
                                   and gemini_key is None else (401, {}))
            elif self.command == "GET" and self.path in PAGES:
                status, payload = ((200, PAGES[self.path]) if gemini_key == [TOKEN]
                                   and bearer is None else (401, {}))
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_CONNECT = respond

    with tempfile.TemporaryDirectory(prefix="a34-gempages-") as tmp, \
            HTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(tmp)
        bindir = root / "bin"
        bindir.mkdir()
        exe = shutil.copy2(source, bindir / "term-llm")
        url = f"http://127.0.0.1:{server.server_port}"
        env = dict(HOME=tmp, PATH=str(bindir), XDG_CONFIG_HOME=str(root / "config"),
                   XDG_CACHE_HOME=str(root / "cache"), XDG_DATA_HOME=str(root / "data"),
                   XDG_STATE_HOME=str(root / "state"), XDG_RUNTIME_DIR=str(root / "runtime"),
                   TMPDIR=tmp, TERM="dumb", NO_COLOR="1", TERM_LLM_SKIP_UPDATE_CHECK="1")
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = url
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "fixture.yaml"
        config.touch(mode=0o600)
        config.write_text(f"""default_provider: gemini
providers:
  gemini:
    type: gemini
    model: {ABSENT}
    allowed_models: [{', '.join((*SHARED, LOCAL_ONLY))}]
    base_url: '{url}/direct-trap'
    api_key: '{DIRECT_KEY}'
proxy:
  url: '{url}'
  token: '{TOKEN}'
  providers: [gemini]
""", encoding="utf-8")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            result = subprocess.run(
                [exe, "--config", str(config), "models", "--provider", "gemini", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
        finally:
            server.shutdown()
            thread.join()

    output = result.stdout + result.stderr
    assert all(value.encode() not in output for value in (TOKEN, DIRECT_KEY)), "fixture auth leaked"
    assert requests == [("GET", DISCOVERY), ("GET", MODELS), ("GET", NEXT)], (
        "expected discovery and exactly two delegated GETs with an encoded page token")
    assert result.returncode == 0, f"delegated Gemini catalog failed (exit {result.returncode})"
    assert json.loads(result.stdout) == [
        {"id": id_, "input_price": -1, "output_price": -1} for id_ in EXPECTED
    ], "expected eligible, dual-allowlisted IDs in first-seen order"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: delegated Gemini pagination preserves filtered first-seen order")
