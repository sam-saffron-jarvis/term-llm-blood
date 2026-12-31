#!/usr/bin/env python3
"""Repeated native model cursors fail atomically, without a third fetch."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit


DISCOVERY = "/_proxy/client/v2/providers"
TOKEN = "synthetic-fixture-token-1234"


def check(binary, root, provider):
    root.mkdir()
    mount = f"/fixture/{provider}"
    first_id, second_id = (f"{provider}-fixture-{n}" for n in (1, 2))
    if provider == "gemini":
        endpoint = mount + "/models"
        cursor = "fixture+page/2=?"
        first_query, second_query = {}, {"pageToken": [cursor]}

        def page(model):
            return {
                "models": [{"name": f"models/{model}",
                            "supportedGenerationMethods": ["generateContent"]}],
                "nextPageToken": cursor,
            }
    else:
        endpoint = mount + "/v1/models"
        cursor = first_id
        first_query = {"limit": ["1000"]}
        second_query = {**first_query, "after_id": [cursor]}

        def page(model):
            return {"data": [{"id": model}], "has_more": True, "last_id": cursor}

    discovery = {"revision": 1, "providers": [{
        "id": provider, "family": "inference",
        "routes": [{"name": provider, "profile": provider, "local_prefix": mount + "/",
                    "websocket": False}],
        "config": {"allowed_models": [first_id, second_id]},
    }]}
    expected = [("GET", DISCOVERY, {}), ("GET", endpoint, first_query),
                ("GET", endpoint, second_query)]
    responses = [discovery, page(first_id), page(second_id)]
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            url = urlsplit(self.path)
            request = self.command, url.path, parse_qs(url.query, keep_blank_values=True)
            index = len(requests)
            requests.append(request)
            if index < len(expected) and request == expected[index]:
                status, body = 200, responses[index]
            else:
                status, body = 404, {"error": "unexpected fixture request"}
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_CONNECT = respond

    env = {"PATH": str(binary.parent), "TERM": "dumb", "NO_COLOR": "1",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, suffix in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                        ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                        ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
                        ("TMPDIR", "tmp")):
        path = root / suffix
        path.mkdir(mode=0o700)
        env[key] = str(path)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        # Reject unintended upstream traffic locally too.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = url
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "config" / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.touch(mode=0o600)
        config.write_text(
            f"default_provider: {provider}\n"
            f"providers:\n  {provider}:\n    type: {provider}\n"
            f"    base_url: '{url}/blocked-direct'\n"
            f"    allowed_models: [{first_id}, {second_id}]\n"
            f"proxy:\n  url: '{url}'\n  token: '{TOKEN}'\n  providers: [{provider}]\n"
            "sessions:\n  enabled: false\n",
            encoding="utf-8",
        )
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            for flags in (("--json",), ()):
                requests.clear()
                result = subprocess.run(
                    [str(binary), "--config", str(config), "models", "--provider", provider,
                     "--refresh", *flags],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                )
                assert requests == expected, (provider, flags, "wrong catalog request trace")
                assert result.returncode != 0, (provider, flags, "repeated cursor accepted")
                assert result.stdout == b"", (provider, flags, "partial catalog output")
                assert result.stderr.strip(), (provider, flags, "missing diagnostic")
                for value in (TOKEN, cursor):
                    assert value.encode() not in result.stderr, (provider, flags, "value echoed")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    source = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="a34-pageloop-") as tmp:
        root = Path(tmp)
        binary = root / "bin" / "term-llm"
        binary.parent.mkdir()
        shutil.copy2(source, binary)
        for provider in ("gemini", "anthropic"):
            check(binary, root / provider, provider)
    print("OK: repeated Gemini and Anthropic catalog cursors fail without partial output or retry")
