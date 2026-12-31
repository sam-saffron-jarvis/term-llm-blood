#!/usr/bin/env python3
"""SDK-free delegated Gemini and Anthropic model listings via loopback only."""

from urllib.parse import urlsplit
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = "/_proxy/client/v2/providers"
TOKEN = "synthetic-fixture-token-1234"
EXPOSED = ("fixture-zeta", "fixture-alpha")
LOCAL_ONLY = "fixture-local-only"
DISCOVERED_ONLY = "fixture-discovered-only"
NOT_IN_CATALOG = "fixture-not-in-catalog"
CATALOG_IDS = (EXPOSED[0], LOCAL_ONLY, DISCOVERED_ONLY, EXPOSED[1], EXPOSED[0])


def provider_case(binary, work, name, suffix, price, catalog):
    work.mkdir()
    config = work / "config" / "term-llm" / "config.yaml"
    config.parent.mkdir(parents=True)
    env = {"PATH": str(binary.parent), "TERM": "dumb", "NO_COLOR": "1",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, dirname in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                         ("XDG_CACHE_HOME", "cache"), ("XDG_DATA_HOME", "data"),
                         ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
                         ("TMPDIR", "tmp")):
        directory = work / dirname
        directory.mkdir(mode=0o700, exist_ok=True)
        env[key] = str(directory)

    mount = f"/fixture/{name}"
    requests = []
    discovery = {"revision": 1, "providers": [{
        "id": name,
        "family": "inference",
        "routes": [{"name": name, "profile": name, "local_prefix": mount + "/",
                    "websocket": False}],
        "config": {"allowed_models": [*EXPOSED, DISCOVERED_ONLY, NOT_IN_CATALOG]},
    }]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            requests.append((self.command, self.path))
            if self.command == "GET" and self.path == DISCOVERY:
                status, payload = 200, discovery
            elif self.command == "GET" and urlsplit(self.path).path == mount + suffix:
                status, payload = 200, catalog
            else:
                status, payload = 404, {"error": "unexpected fixture request"}
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_CONNECT = respond

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        # Even an unintended upstream request is routed to the rejecting fixture.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = url
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config.write_text(
            f"default_provider: {name}\n"
            f"providers:\n  {name}:\n    type: {name}\n"
            f"    base_url: '{url}/blocked-direct'\n"
            f"    allowed_models: [{', '.join((*EXPOSED, LOCAL_ONLY, NOT_IN_CATALOG))}]\n"
            f"proxy:\n  url: '{url}'\n  token: '{TOKEN}'\n  providers: [{name}]\n",
            encoding="utf-8",
        )
        config.chmod(0o600)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            def listing(*options):
                start = len(requests)
                result = subprocess.run(
                    [str(binary), "models", "--provider", name, *options],
                    cwd=work, env=env, capture_output=True, text=True, timeout=10,
                )
                assert TOKEN not in result.stdout and TOKEN not in result.stderr, (
                    name, "proxy token echoed")
                assert result.returncode == 0, (name, options, result.returncode)
                trace = requests[start:]
                # Avoid logging unexpected URL query strings in failure output.
                query = "?limit=1000" if name == "anthropic" else ""
                assert trace == [("GET", DISCOVERY), ("GET", mount + suffix + query)], (
                    name, "unexpected discovery/catalog request trace")
                return result.stdout

            expected = [dict(id=id_, input_price=price, output_price=price) for id_ in EXPOSED]
            assert json.loads(listing("--json")) == expected, (name, "unexpected JSON list")
            text = (f"Available models from {name}:\n\n"
                    + "".join(f"  {id_}\n" for id_ in EXPOSED)
                    + f"\nTo use a model, add to your config:\n  providers:\n"
                      f"    {name}:\n      model: <model-name>\n")
            assert listing() == text, (name, "unexpected text list")
        finally:
            server.shutdown()
            worker.join()


def main(source):
    with tempfile.TemporaryDirectory(prefix="a33-gmodels-") as tmp:
        root = Path(tmp)
        binary = root / "bin" / "term-llm"
        binary.parent.mkdir()
        shutil.copy2(source, binary)
        provider_case(binary, root / "gemini", "gemini", "/models", -1, {"models": [
            {"name": f"models/{id_}", "supportedGenerationMethods": ["generateContent"]}
            for id_ in CATALOG_IDS
        ]})
        provider_case(binary, root / "anthropic", "anthropic", "/v1/models", 0,
                      {"data": [{"id": id_} for id_ in CATALOG_IDS], "has_more": False})


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]).resolve(strict=True))
    print("OK: SDK-free delegated Gemini and Anthropic catalogs honor both allowlists")
