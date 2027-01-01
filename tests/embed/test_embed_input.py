#!/usr/bin/env python3
"""Blood A46 input boundaries: run with python3 -B tests/embed/test_embed_input.py ./term-llm."""

import json
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


MAX_INPUTS = 128
MAX_BYTES = 512 * 1024
VECTOR = [0.5, -0.25]


class EmbeddingHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        self.server.connections += 1
        super().setup()

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1024 * 1024:
            self.send_error(413)
            return
        body = json.loads(self.rfile.read(size))
        self.server.posts.append((self.path, body))
        texts = body.get("input")
        if not isinstance(texts, list):
            self.send_error(400)
            return
        reply = json.dumps({
            "model": "fixture-result",
            "data": [{"index": i, "embedding": VECTOR} for i in range(len(texts))],
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_args):
        pass


@contextmanager
def loopback():
    with HTTPServer(("127.0.0.1", 0), EmbeddingHandler) as server:
        server.connections = 0
        server.posts = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=4)
            assert not thread.is_alive(), "loopback server did not stop"


def check(binary, root, server):
    env = {key: str(root / name) for key, name in (
        ("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"), ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"), ("TMPDIR", "tmp"),
    )}
    for directory in env.values():
        Path(directory).mkdir(mode=0o700)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir()
    config.write_text(
        "embed:\n"
        "  provider: fixture\n"
        "  providers:\n"
        "    fixture:\n"
        "      model: baseline\n"
        f"      base_url: http://127.0.0.1:{server.server_port}/v1\n",
        encoding="utf-8",
    )
    env.update(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", TERM="dumb", NO_COLOR="1",
               TMP=env["TMPDIR"], TEMP=env["TMPDIR"], TERM_LLM_CONFIG=str(config),
               TERM_LLM_SKIP_UPDATE_CHECK="1")

    def run(*args, data=None):
        source = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
        return subprocess.run(
            [binary, "embed", *args], cwd=root, env=env, capture_output=True,
            timeout=6, **source,
        )

    expected_posts = 0

    def accepted(label, args, expected, *, data=None, array=False):
        nonlocal expected_posts
        proc = run(*args, data=data)
        assert proc.returncode == 0, (label, proc.returncode, proc.stderr[:300])
        expected_posts += 1
        assert (server.connections, len(server.posts)) == (expected_posts, expected_posts), label
        path, body = server.posts[-1]
        assert path == "/v1/embeddings", (label, path)
        assert body == {"model": "baseline", "input": expected, "encoding_format": "float"}, label
        if array:
            assert [json.loads(line) for line in proc.stdout.splitlines()] == [VECTOR] * len(expected), label
        else:
            result = json.loads(proc.stdout)
            assert result["embeddings"] == [
                {"text": text, "index": i, "vector": VECTOR} for i, text in enumerate(expected)
            ], label

    def rejected(label, args, data=None):
        proc = run(*args, data=data)
        assert proc.returncode != 0, label
        assert not proc.stdout, (label, proc.stdout[:300])
        assert (server.connections, len(server.posts)) == (expected_posts, expected_posts), label

    file1, file2 = "piece, [1].txt", "piece-2.txt"
    text1, text2 = ' \tcafé "雪"\\\r\n ', "\t \n"
    (root / file1).write_bytes(text1.encode("utf-8"))
    (root / file2).write_bytes(text2.encode("utf-8"))
    stdin = "\u2003 \r\nβ\t語\n🧪\u00a0 \t\n".encode("utf-8")
    accepted("mixed argv, repeated literal files, and trimmed stdin", [
        "  α ", "-f" + file1, "", "--file=" + file2, "--file", file1,
        "--dimensions=0", "--", "-literal",
    ], ["  α ", "", "-literal", text1, text2, text1, "β\t語\n🧪"], data=stdin)
    accepted("blank stdin is not a batch item", ["  only  "], ["  only  "], data=b" \r\n\t")

    (root / "bad-utf8.txt").write_bytes(b"ok\xe2\x82")
    (root / "linked.txt").symlink_to(file1)
    os.mkfifo(root / "pipe.txt", 0o600)
    for label, args, data in (
        ("no input via devnull", [], None),
        ("only blank stdin", [], b" \r\n\t"),
        ("missing file argument", ["text", "-f"], None),
        ("blank output path", ["text", "-o", ""], None),
        ("whitespace output path", ["text", "--output=  "], None),
        ("missing file", ["text", "-f", "missing.txt"], None),
        ("invalid UTF-8 file", ["text", "-f", "bad-utf8.txt"], None),
        ("invalid UTF-8 stdin", ["text"], b"bad \xff"),
        ("leaf symlink", ["text", "-f", "linked.txt"], None),
        ("FIFO", ["text", "-f", "pipe.txt"], None),
        ("negative dimensions", ["text", "--dimensions=-1"], None),
        ("fractional dimensions", ["text", "--dimensions=1.5"], None),
        ("oversized dimensions", ["text", "--dimensions=16385"], None),
        ("plain batch", ["text", "--format=plain", "-f", file1], None),
        ("single similarity", ["text", "--similarity"], None),
        ("aggregate count exceeded", ["text"] * (MAX_INPUTS - 1) + ["-f", file1], b"last"),
        ("stdin whitespace counts toward raw bytes", ["x"], b" " * MAX_BYTES),
        ("encoded request exceeds transport ceiling", [], b"\x00" * (MAX_BYTES // 2)),
    ):
        rejected(label, args, data)

    # Each file is within the byte ceiling; repeating it plus one argv byte
    # exceeds the ceiling even though the aggregate codepoint count is below it.
    # Stay below the wire limit even if the non-ASCII characters are escaped.
    half = "é" * 8192 + "a" * (MAX_BYTES // 2 - 16384)
    (root / "half.txt").write_bytes(half.encode("utf-8"))
    rejected("aggregate UTF-8 bytes exceeded", ["x", "-f", "half.txt", "-f", "half.txt"])
    accepted("exact byte ceiling", ["--format=array", "-f", "half.txt", "-f", "half.txt"],
             [half, half], array=True)
    accepted("exact count ceiling", ["--format=array", *(["text"] * MAX_INPUTS)],
             ["text"] * MAX_INPUTS, array=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="a46-input-") as work, loopback() as server:
        check(Path(sys.argv[1]).resolve(strict=True), Path(work), server)
    print("OK: embed preserves ordered inputs and rejects invalid input before network I/O")
