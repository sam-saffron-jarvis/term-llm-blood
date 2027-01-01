#!/usr/bin/env python3
"""A46/g31: exercise named embeddings against a synthetic local HTTP server."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread


ENDPOINT = "/v1/embeddings"
TOKEN = "fixture-token"


def reply(model, items, **extra):
    return {
        "object": "list",
        "model": model,
        "data": [
            {"object": "embedding", "index": index, "embedding": vector}
            for index, vector in items
        ],
        **extra,
    }


def expected_post(model, texts, **extra):
    return (
        "POST", ENDPOINT, ["application/json"], [f"Bearer {TOKEN}"],
        {"model": model, "input": texts, "encoding_format": "float", **extra},
    )


def fixture_handler(requests, replies):
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def parse_request(self):
            if not super().parse_request():
                return False
            # Capture even unexpected methods or paths so extra calls cannot pass.
            body = None
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if 0 < size <= 16_384:
                    body = json.loads(self.rfile.read(size))
            except ValueError:
                pass
            requests.append((
                self.command, self.path, self.headers.get_all("Content-Type"),
                self.headers.get_all("Authorization"), body,
            ))
            return True

        def do_POST(self):
            index = len(requests) - 1
            if self.path != ENDPOINT or index >= len(replies):
                self.send_error(404)
                return
            body = json.dumps(replies[index]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    return Handler


def private_env(root):
    # Allowlist the entire environment; do not inherit proxies, keys, or config.
    env = {
        "PATH": os.defpath,
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }
    for key, name in {
        "HOME": "home",
        "XDG_CONFIG_HOME": "config",
        "XDG_CACHE_HOME": "cache",
        "XDG_DATA_HOME": "data",
        "XDG_STATE_HOME": "state",
        "XDG_RUNTIME_DIR": "runtime",
        "XDG_CONFIG_DIRS": "config-dirs",
        "XDG_DATA_DIRS": "data-dirs",
        "TMPDIR": "tmp",
    }.items():
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    return env


def exercise(exe, root, port):
    env = private_env(root)
    config_dir = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
    config_dir.mkdir(mode=0o700)
    config = config_dir / "config.yaml"
    config.write_text(
        "embed:\n"
        "  provider: fixture\n"
        "  providers:\n"
        "    fixture:\n"
        f"      base_url: http://127.0.0.1:{port}/v1\n"
        "      model: baseline\n"
        f"      api_key: {TOKEN}\n",
        encoding="utf-8",
    )
    env["TERM_LLM_CONFIG"] = str(config)
    cwd = root / "workspace"
    cwd.mkdir(mode=0o700)

    def invoke(*args, stdin=None):
        input_args = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
        result = subprocess.run(
            [str(exe), "embed", *args], cwd=cwd, env=env,
            capture_output=True, encoding="utf-8", timeout=15, **input_args,
        )
        assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
        return result.stdout

    first = json.loads(invoke("alpha"))
    assert first == {
        "model": "fixture-reported",
        "dimensions": 2,
        "embeddings": [{"text": "alpha", "index": 0, "vector": [0.25, -2]}],
        "usage": {"prompt_tokens": 4, "total_tokens": 9},
    }, first

    # The response has index 1 before index 0; array output must not sort it.
    batch = invoke("-p", "fixture:override", "--dimensions", "2", "--format", "array",
                   "alpha", "beta")
    assert [json.loads(line) for line in batch.splitlines()] == [[0, 1], [1, 0]], batch

    pipe = invoke("--format", "plain", stdin=" \tpipe café\n\n")
    assert [float(line) for line in pipe.splitlines()] == [-0.5, 1.25], pipe

    (cwd / "a.txt").write_text(" first file\n", encoding="utf-8")
    (cwd / "b.txt").write_text("second\nfile\n", encoding="utf-8")
    export = cwd / "score.txt"
    assert not export.exists()
    output = invoke("-f", "a.txt", "-f", "b.txt", "--similarity", "-o", export.name)
    assert output == "", output
    assert export.is_file(), "similarity did not create the requested export"
    score = export.read_text(encoding="utf-8").splitlines()
    assert len(score) == 1 and math.isclose(float(score[0]), 0.6, rel_tol=0, abs_tol=5e-7), score


def journey(exe):
    requests = []
    replies = [
        reply("fixture-reported", [(0, [0.25, -2])], usage={"prompt_tokens": 4, "total_tokens": 9}),
        reply("override", [(1, [0, 1]), (0, [1, 0])]),
        reply("baseline", [(0, [-0.5, 1.25])]),
        reply("baseline", [(0, [1, 0]), (1, [3, 4])]),
    ]
    handler = fixture_handler(requests, replies)
    with tempfile.TemporaryDirectory(prefix="a46-embed-") as tmp:
        with HTTPServer(("127.0.0.1", 0), handler) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                exercise(exe, Path(tmp).resolve(), server.server_port)
            finally:
                server.shutdown()
                thread.join()

    assert requests == [
        expected_post("baseline", ["alpha"]),
        expected_post("override", ["alpha", "beta"], dimensions=2),
        expected_post("baseline", ["pipe café"]),
        expected_post("baseline", [" first file\n", "second\nfile\n"]),
    ], requests


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_embed_journey.py /absolute/executable")
    journey(Path(sys.argv[1]))
    print("OK: named embeddings, batch wire order, stdin and file similarity export")
