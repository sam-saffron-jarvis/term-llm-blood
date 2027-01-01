#!/usr/bin/env python3
"""Run a physically standalone Zen CLI against an ID catalog loopback peer."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


TOKEN = "b8c-catalog-synthetic-key"
PRIVATE = "b8c-fixture-metadata-not-for-output"
MOUNT = "/custom/tenant/zen"
MODEL_IDS = ["org/Zeta:trial", "alpha"]
FREE = ["Big-Pickle", "BIG_PICKLE", "bigpickle", "Big Pickle", "beta-FrEe"]


def document(ids):
    return json.dumps({"data": [
        {"id": id_, "name": PRIVATE, "pricing": {"prompt": "0.12"}, "owned_by": PRIVATE}
        for id_ in ids
    ]}).encode()


def check(binary):
    requests = []
    response = [(200, document([
        "not-allowed", FREE[0], MODEL_IDS[0], *FREE[1:], "Alpha", MODEL_IDS[1], MODEL_IDS[0],
    ]))]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            authorized = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            bodyless = self.headers.get("Content-Length") in (None, "0") and not self.headers.get(
                "Transfer-Encoding"
            )
            requests.append((self.command, self.path, authorized, bodyless))
            if self.command == "GET" and self.path == MOUNT + "/models" and authorized and bodyless:
                status, body = response[0]
            else:
                status, body = 404, b"{}"
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_POST = do_HEAD = do_OPTIONS = do_CONNECT = respond

    with tempfile.TemporaryDirectory(prefix="b8c-cat-", dir="/tmp") as temp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(temp)
        for name in ("bin", "home", "config", "data", "state", "cache", "tmp", "repo"):
            (root / name).mkdir(mode=0o700)
        cli = root / "bin" / "term-llm"
        shutil.copy2(binary, cli)
        assert list(cli.parent.iterdir()) == [cli]
        origin = f"http://127.0.0.1:{server.server_port}"
        env = {
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "TMPDIR": str(root / "tmp"),
            "PATH": str(cli.parent),
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "TERM_LLM_OFFLINE": "1",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key in ("http_proxy", "https_proxy", "all_proxy"):
            env[key] = env[key.upper()] = origin
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        config = root / "fixture.yaml"
        allowed = [*reversed(MODEL_IDS), *[id_ for id_ in FREE if " " not in id_], "configured-only"]
        config.write_text(f"""default_provider: zen
provider_discovery: config
providers:
  zen:
    api_key: {TOKEN}
    base_url: {origin}{MOUNT}
    model: {MODEL_IDS[0]}
    allowed_models: {json.dumps(allowed)}
""", encoding="utf-8")

        config.chmod(0o600)

        def run(*extra):
            start = len(requests)
            result = subprocess.run(
                [str(cli), "--config", str(config), "models", "-p", "zen", *extra],
                cwd=root / "repo", env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=8, check=False,
            )
            output = result.stdout + result.stderr
            assert TOKEN not in output and PRIVATE not in output, "private fixture data leaked"
            assert requests[start:] == [("GET", MOUNT + "/models", True, True)], (
                extra, requests[start:], result.returncode, result.stderr,
            )
            return result

        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            result = run("--json")
            assert result.returncode == 0 and not result.stderr, result
            assert json.loads(result.stdout) == [{"id": id_} for id_ in MODEL_IDS], result.stdout
            result = run("--json", "--refresh")
            assert result.returncode == 0 and not result.stderr, result
            assert json.loads(result.stdout) == [{"id": id_} for id_ in MODEL_IDS], result.stdout
            result = run()
            assert result.returncode == 0 and not result.stderr, result
            assert result.stdout == (
                "Available models from zen:\n\n"
                + "".join(f"  {id_}\n" for id_ in MODEL_IDS)
                + "\nTo use a model, add to your config:\n  providers:\n    zen:\n      model: <model-name>\n"
            ), result.stdout

            response[0] = (200, document(FREE))
            result = run("--json")
            assert result.returncode == 0 and not result.stderr and result.stdout == "[]\n", result

            for body in (b'["alpha"]', b'{"data":{}}', b'{"data":[{"id":"alpha","i\\u0064":"beta"}]}', b'\xff'):
                response[0] = (200, body)
                result = run("--json")
                assert result.returncode != 0 and not result.stdout and "invalid" in result.stderr, result
        finally:
            server.shutdown()
            thread.join(timeout=3)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: standalone direct Zen catalog serves only admitted live IDs and rejects malformed replies")
