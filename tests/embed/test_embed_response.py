#!/usr/bin/env python3
"""Embed response boundary; run with python3 -B tests/embed/test_embed_response.py ./term-llm."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


POST_PATH = "/v1/embeddings"
REDIRECT_PATH = "/redirect-a46-private-location"
TOKEN = "a46-fixture-token"
RESPONSE_MARKER = "a46-private-response-marker"
INPUTS = ["alpha", "beta"]
FIRST = {"index": 1, "embedding": [0, 1]}
SECOND = {"index": 0, "embedding": [1, 0]}


def response(data, model=RESPONSE_MARKER):
    return json.dumps({"model": model, "data": data}).encode("utf-8")


GOOD = response([FIRST, SECOND])


class Handler(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *_args):
        pass

    def handle_request(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(min(length, 4096))
        self.server.calls.append(
            (self.command, self.path, self.headers.get("Authorization"), body)
        )
        status, payload = self.server.reply
        if len(self.server.calls) > 1 or self.path != POST_PATH:
            # A retry or redirect would otherwise succeed and export this reply.
            status, payload = 200, GOOD
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            if status in (302, 307):
                self.send_header(
                    "Location", f"http://127.0.0.1:{self.server.server_port}{REDIRECT_PATH}"
                )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            # Rejecting an oversized Content-Length may close before the body arrives.
            if len(payload) <= 1024 * 1024:
                raise

    do_POST = handle_request
    do_GET = handle_request
    do_HEAD = handle_request


def run_case(binary, name, status, payload, *, valid=False, write_export=True):
    with TemporaryDirectory(prefix="term-llm-a46-response-") as temp:
        root = Path(temp)
        env = {
            "PATH": "/usr/bin:/bin",
            "TERM": "dumb",
            "NO_COLOR": "1",
            "LANG": "C.UTF-8",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key in (
            "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
        ):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        env["TERM_LLM_CONFIG"] = str(config)
        export = root / "vectors.json"
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.reply = (status, payload)
            server.calls = []
            config.write_text(
                "embed:\n"
                "  provider: fixture\n"
                "  providers:\n"
                "    fixture:\n"
                f"      base_url: http://127.0.0.1:{server.server_port}/v1\n"
                "      model: baseline\n"
                f"      api_key: {TOKEN}\n",
                encoding="utf-8",
            )
            thread = Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
            )
            thread.start()
            try:
                args = [str(binary), "embed"]
                if write_export:
                    args.extend(["-o", str(export)])
                result = subprocess.run(
                    [*args, *INPUTS], cwd=root, env=env,
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                )
            finally:
                server.shutdown()
                thread.join()

        calls = [(method, path) for method, path, _, _ in server.calls]
        assert calls == [("POST", POST_PATH)], (name, calls)
        _, _, auth, body = server.calls[0]
        assert auth == f"Bearer {TOKEN}", (name, "unexpected authorization")
        assert json.loads(body) == {
            "model": "baseline", "input": INPUTS, "encoding_format": "float",
        }, (name, "unexpected request body")
        assert result.stdout == b"", (name, "unexpected stdout")
        if valid:
            assert result.returncode == 0, (name, result.returncode, result.stderr)
            assert json.loads(export.read_text(encoding="utf-8")) == {
                "model": RESPONSE_MARKER,
                "dimensions": 2,
                "embeddings": [
                    {"index": 1, "text": "alpha", "vector": [0, 1]},
                    {"index": 0, "text": "beta", "vector": [1, 0]},
                ],
            }, name
        else:
            assert result.returncode > 0, (name, result.returncode)
            for marker in (RESPONSE_MARKER, TOKEN, REDIRECT_PATH):
                assert marker.encode() not in result.stderr, (name, "diagnostic leaked fixture data")
            assert not export.exists() and not export.is_symlink(), (name, "export was created")


def main(binary):
    run_case(binary, "valid reverse-index control", 200, GOOD, valid=True)
    cases = [
        # Valid JSON on non-200 distinguishes status validation from decode errors.
        ("success status other than 200", 201, GOOD),
        ("rate limit", 429, GOOD),
        ("GET redirect", 302, GOOD),
        ("POST redirect", 307, GOOD),
        ("truncated JSON", 200, GOOD[:-1]),
        ("trailing invalid JSON", 200, GOOD + b" !"),
        ("wrong data shape", 200, response(FIRST)),
        ("missing row", 200, response([SECOND])),
        ("extra row", 200, response([FIRST, SECOND, SECOND])),
        ("duplicate index", 200, response([FIRST, FIRST])),
        ("negative index", 200, response([FIRST, dict(SECOND, index=-1)])),
        ("index out of range", 200, response([FIRST, dict(SECOND, index=2)])),
        ("fractional index", 200, response([FIRST, dict(SECOND, index=0.5)])),
        ("missing index", 200, response([FIRST, {"embedding": [1, 0]}])),
        ("empty vector", 200, response([FIRST, dict(SECOND, embedding=[])])),
        ("unequal widths", 200, response([FIRST, dict(SECOND, embedding=[1])])),
        ("wrong vector shape", 200, response([FIRST, dict(SECOND, embedding="[1, 0]")])),
        ("nonnumeric component", 200, response([FIRST, dict(SECOND, embedding=["1", 0])])),
        ("null component", 200, response([FIRST, dict(SECOND, embedding=[None, 0])])),
        ("boolean component", 200, response([FIRST, dict(SECOND, embedding=[True, 0])])),
        ("NaN component", 200, GOOD.replace(b"[1, 0]", b"[NaN, 0]")),
        ("infinite component", 200, GOOD.replace(b"[1, 0]", b"[Infinity, 0]")),
        ("overflowing JSON number", 200, GOOD.replace(b"[1, 0]", b"[1e10000, 0]")),
        ("oversized vector width", 200, response([
            dict(item, embedding=[0] * 16385) for item in (FIRST, SECOND)
        ])),
        ("oversized encoded reply", 200, response([FIRST, SECOND], RESPONSE_MARKER + "x" * (1024 * 1024))),
    ]
    for name, status, payload in cases:
        run_case(binary, name, status, payload)
    run_case(
        binary, "late invalid row cannot emit partial stdout", 200,
        response([FIRST, dict(SECOND, embedding=[1])]), write_export=False,
    )
    print("OK: embed rejects unsafe responses without retry, leakage, or export")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True))
