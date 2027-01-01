#!/usr/bin/env python3
"""Blood A47 file boundaries: python3 -B tests/transcribe/test_transcribe_files.py /path/to/term-llm."""

import os
import subprocess
import sys
import tempfile
import threading
import wave
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class WhisperHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(2)
        self.server.connections += 1
        super().setup()

    def do_CONNECT(self):
        self.send_error(403)

    def do_POST(self):
        self.server.posts.append(self.path)
        size = self.headers.get("Content-Length", "")
        if self.path != "/inference" or not size.isdecimal() or len(size) > 5:
            self.send_error(400)
            return
        size = int(size)
        if not 0 < size <= 64 * 1024 or len(self.rfile.read(size)) != size:
            self.send_error(400)
            return
        reply = b'{"text":"fixture transcript"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_args):
        pass


@contextmanager
def loopback():
    with HTTPServer(("127.0.0.1", 0), WhisperHandler) as server:
        server.connections = 0
        server.posts = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive(), "loopback server did not stop"


def check(binary, root, endpoint):
    env = {key: str(root / name) for key, name in (
        ("HOME", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
        ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
        ("XDG_RUNTIME_DIR", "runtime"), ("TMPDIR", "tmp"), ("PATH", "empty-path"),
    )}
    for directory in env.values():
        Path(directory).mkdir(mode=0o700)
    env.update(TERM_LLM_SKIP_UPDATE_CHECK="1", TERM="dumb", NO_COLOR="1",
               HTTP_PROXY=endpoint, HTTPS_PROXY=endpoint, ALL_PROXY=endpoint)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir()
    config.write_text(f"providers:\n  local_whisper:\n    base_url: {endpoint}\n", encoding="utf-8")

    inputs = root / "private-input-directory-marker"
    inputs.mkdir(mode=0o700)
    wav = inputs / "fixture.wav"
    with wave.open(str(wav), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x00\xff\x80\x00")
    (inputs / "wrong.txt").write_bytes(wav.read_bytes())
    (inputs / "empty.wav").touch()
    (inputs / "directory.wav").mkdir()
    (inputs / "linked.wav").symlink_to(wav.name)
    os.mkfifo(inputs / "pipe.wav", 0o600)

    def run(name, *flags):
        return subprocess.run(
            [binary, "transcribe", str(inputs / name), "--provider", "local", *flags],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=6,
        )

    unreadable = (b"file", b"read", b"regular")
    for name, diagnostics in (
        ("missing.wav", unreadable),
        ("wrong.txt", (b"extension", b"format")),
        ("empty.wav", (b"empty", b"zero")),
        ("directory.wav", unreadable),
        ("linked.wav", (*unreadable, b"symlink")),
        ("pipe.wav", unreadable),
    ):
        proc = run(name)
        assert proc.returncode > 0, (name, "expected a normal failure", proc.returncode)
        assert not proc.stdout, (name, "invalid input produced stdout")
        assert b"private-input-directory-marker" not in proc.stderr, (name, "path disclosed")
        assert os.fsencode(root) not in proc.stderr, (name, "path disclosed")
        stderr = proc.stderr.lower()
        assert b"transcribing " not in stderr, (name, "progress before validation")
        assert any(term in stderr for term in diagnostics), (name, "missing file diagnostic")

    # Same route and cwd must work: the only request should be this regular WAV.
    proc = run(wav.name, "--porcelain")
    assert proc.returncode == 0, ("valid WAV on same route failed", proc.returncode)
    assert proc.stdout == b"fixture transcript\n", "valid WAV did not return the fixture text"
    assert not proc.stderr, "valid porcelain transcription produced stderr"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="a47-files-") as work:
        with loopback() as server:
            check(sys.argv[1], Path(work).absolute(), f"http://127.0.0.1:{server.server_port}")
        assert (server.connections, server.posts) == (1, ["/inference"]), (
            "invalid files must not reach loopback", server.connections, len(server.posts),
        )
    print("OK: transcribe rejects invalid files before network I/O without exposing full paths")
