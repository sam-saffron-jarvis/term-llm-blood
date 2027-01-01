#!/usr/bin/env python3
"""Blood embed output, exclusive export, and ranked cosine boundaries."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading


MODEL = "baseline"
QUERY = "private fixture query"
RANKED = (QUERY, "negative", "positive one", "zero", "positive two")
VECTORS = {
    QUERY: [3, 4],
    "negative": [-5, 0],
    "positive one": [0, 2],
    "zero": [0, 0],
    "positive two": [0, 10],
    "malformed": [],
}


def check(binary):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), body))
            texts = body["input"]
            payload = json.dumps({
                "model": MODEL,
                "data": [
                    {"index": len(texts) - 1 - i, "embedding": VECTORS[text]}
                    for i, text in enumerate(texts)
                ],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with tempfile.TemporaryDirectory(prefix="a46-export-") as tmp, \
            HTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(tmp)
        config = root / "config" / "term-llm" / "config.yaml"
        config.parent.mkdir(parents=True)
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_STATE_HOME": str(root / "state"),
            "TMPDIR": str(root / "tmp"),
            "TERM_LLM_CONFIG": str(config),
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM": "dumb",
        }
        for key in ("HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "TMPDIR"):
            Path(env[key]).mkdir()
        config.write_text(
            "embed:\n  provider: fixture\n  providers:\n    fixture:\n"
            f"      base_url: http://127.0.0.1:{server.server_port}/v1\n"
            f"      model: {MODEL}\n      api_key: fixture-token\n",
            encoding="utf-8",
        )

        def run(texts, *flags, request_required=True):
            start = len(requests)
            result = subprocess.run(
                [str(binary), "embed", *flags, *texts],
                stdin=subprocess.DEVNULL, capture_output=True, cwd=root,
                env=env, timeout=10, umask=0,
            )
            expected = [("/v1/embeddings", "Bearer fixture-token", {
                "input": list(texts), "model": MODEL, "encoding_format": "float",
            })]
            actual = requests[start:]
            assert actual == expected or (not request_required and not actual), actual
            return result

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for name, texts, flags in (
                ("json", (QUERY,), ("--format=json",)),
                ("array", (QUERY, "negative"), ("--format=array",)),
                ("plain", (QUERY,), ("--format=plain",)),
                ("ranked", RANKED, ("--format=plain", "--similarity")),
            ):
                normal = run(texts, *flags)
                assert normal.returncode == 0 and normal.stdout.endswith(b"\n"), normal
                assert QUERY.encode() not in normal.stderr, normal.stderr
                if name == "json":
                    assert json.loads(normal.stdout)["embeddings"][0]["vector"] == [3, 4]
                elif name == "array":
                    assert [json.loads(line) for line in normal.stdout.splitlines()] == [[3, 4], [-5, 0]]
                elif name == "plain":
                    assert [float(line) for line in normal.stdout.splitlines()] == [3, 4]
                else:
                    check_ranking(normal.stdout)

                output = root / f"{name}.out"
                exported = run(texts, *flags, "-o", str(output))
                assert exported.returncode == 0 and exported.stdout == b"", exported
                assert exported.stderr.strip() and QUERY.encode() not in exported.stderr, exported
                mode = output.lstat().st_mode
                assert stat.S_ISREG(mode) and stat.S_IMODE(mode) == 0o600, oct(mode)
                assert output.read_bytes() == normal.stdout, name

            pair = run(("zero", QUERY), "--similarity")
            assert pair.returncode == 0, pair
            assert re.fullmatch(rb"-?\d+\.\d{6}\n", pair.stdout), pair.stdout
            assert float(pair.stdout) == 0, pair.stdout

            existing = root / "existing.out"
            existing.write_bytes(b"existing output sentinel\x00\n")
            target = root / "live-target"
            target.write_bytes(b"live link target sentinel\x00\n")
            live = root / "live-link"
            live.symlink_to(target.name)
            missing_target = root / "absent-target"
            dangling = root / "dangling-link"
            dangling.symlink_to(missing_target.name)
            protected = (existing, target, live, dangling)
            before = [snapshot(path) for path in protected]
            for path in (existing, live, dangling):
                refused = run((QUERY,), "-o", str(path), request_required=False)
                assert refused.returncode != 0 and refused.stdout == b"", refused
                assert [snapshot(p) for p in protected] == before, path
                assert not os.path.lexists(missing_target), missing_target

            missing_output = root / "malformed.out"
            malformed = run(("malformed",), "-o", str(missing_output))
            assert malformed.returncode != 0 and malformed.stdout == b"", malformed
            assert not os.path.lexists(missing_output), missing_output
        finally:
            server.shutdown()
            thread.join()


def snapshot(path):
    info = path.lstat()
    content = os.readlink(path) if stat.S_ISLNK(info.st_mode) else path.read_bytes()
    return info.st_ino, info.st_mode, content


def check_ranking(output):
    rows = []
    for line in output.decode("utf-8").splitlines():
        match = re.fullmatch(r"(\d+)\. (-?\d+\.\d{6})  (.+)", line)
        assert match, line
        rank, score, name = match.groups()
        rows.append((int(rank), float(score), name))
    assert rows == [
        (1, 0.8, "positive one"),
        (2, 0.8, "positive two"),
        (3, 0.0, "zero"),
        (4, -0.6, "negative"),
    ], rows


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: embed output parity, exclusive private export, and signed cosine ranking")
