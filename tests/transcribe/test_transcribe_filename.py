#!/usr/bin/env python3
"""Blood A47 multipart filenames: python3 -B tests/transcribe/test_transcribe_filename.py /absolute/term-llm."""

import io
import subprocess
import sys
import tempfile
import threading
import wave
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


BASENAME = 'take "one"\\part;final.WAV'
EXPECTED_DISPOSITION = rb'form-data; name="file"; filename="take \"one\"\\part;final.WAV"'
REPLY = b'{"text":"filename fixture transcript"}'


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        self.server.connections += 1
        super().setup()

    def log_message(self, *_args):
        pass

    def do_CONNECT(self):
        self.send_error(403)

    def do_POST(self):
        if self.path != "/inference":
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400)
            return
        if self.headers.get("Transfer-Encoding") or not 0 < size <= 16 * 1024:
            self.send_error(400)
            return
        body = self.rfile.read(size)
        if len(body) != size:
            self.send_error(400)
            return
        self.server.uploads.append((self.headers.get("Content-Type", ""), body))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(REPLY)))
        self.end_headers()
        self.wfile.write(REPLY)


def check_upload(content_type, body, audio):
    mime = Message()
    mime["Content-Type"] = content_type
    assert mime.get_content_type() == "multipart/form-data", content_type
    boundary = mime.get_boundary()
    assert boundary, "missing multipart boundary"
    parts = body.split(b"--" + boundary.encode("ascii"))
    assert parts[0] == b"" and parts[-1] == b"--\r\n", "invalid multipart framing"

    file_parts = []
    for part in parts[1:-1]:
        assert part.startswith(b"\r\n") and part.endswith(b"\r\n"), "invalid part framing"
        header, separator, payload = part[2:-2].partition(b"\r\n\r\n")
        assert separator, "missing multipart header terminator"
        dispositions = []
        content_types = []
        for line in header.split(b"\r\n"):
            key, colon, value = line.partition(b":")
            assert colon, "invalid multipart header"
            if key.lower() == b"content-disposition":
                dispositions.append(value.strip())
            elif key.lower() == b"content-type":
                content_types.append(value.strip())
        assert len(dispositions) == 1, "missing or duplicate Content-Disposition"
        if b"filename=" in dispositions[0].lower():
            file_parts.append((dispositions[0], content_types, payload))

    assert len(file_parts) == 1, "expected a single multipart filename"
    disposition, content_types, payload = file_parts[0]
    assert disposition == EXPECTED_DISPOSITION, disposition
    assert content_types == [b"application/octet-stream"], content_types
    assert payload == audio, "multipart upload changed the synthetic WAV bytes"


def check(binary, root, server):
    env = {key: str(root / name) for key, name in (
        ("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"), ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
        ("TMPDIR", "tmp"), ("PATH", "empty-path"),
    )}
    for directory in env.values():
        Path(directory).mkdir(mode=0o700)
    endpoint = f"http://127.0.0.1:{server.server_port}"
    env.update(HTTP_PROXY=endpoint, HTTPS_PROXY=endpoint, ALL_PROXY=endpoint,
               TERM_LLM_SKIP_UPDATE_CHECK="1", TERM="dumb", LC_ALL="C.UTF-8")
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir()
    config.write_text(f"providers:\n  local_whisper:\n    base_url: {endpoint}\n", encoding="utf-8")

    def run(path):
        return subprocess.run(
            [binary, "transcribe", "--provider", "local", str(path.relative_to(root))],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
        )

    nested = root / "fixture-private-directory" / "nested"
    nested.mkdir(parents=True)
    fixture = io.BytesIO()
    with wave.open(fixture, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\xff\x80\x00\xff\xfe\r\n")
    audio = fixture.getvalue()
    path = nested / BASENAME
    path.write_bytes(audio)
    proc = run(path)
    assert proc.returncode == 0, (proc.returncode, proc.stderr[:300])
    assert proc.stdout == b"filename fixture transcript\n", proc.stdout[:300]
    assert proc.stderr == f"Transcribing {BASENAME} (audio/wav)...\n".encode(), proc.stderr[:300]
    assert (server.connections, len(server.uploads)) == (1, 1), "expected exactly one upload"
    content_type, body = server.uploads[0]
    check_upload(content_type, body, audio)

    for control in ("\r", "\n", "\x1b"):
        path = nested / f"unsafe{control}part.WAV"
        path.write_bytes(audio)
        proc = run(path)
        assert proc.returncode != 0, f"accepted basename control {control!r}"
        assert not proc.stdout, proc.stdout[:300]
        assert proc.stderr and b"Transcribing " not in proc.stderr, proc.stderr[:300]
        assert path.name.encode() not in proc.stderr, "diagnostic leaked the unsafe basename"
        assert (server.connections, len(server.uploads)) == (1, 1), "unsafe basename reached HTTP"


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="a47-filename-") as tmp, HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.connections = 0
        server.uploads = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            check(sys.argv[1], Path(tmp), server)
        finally:
            server.shutdown()
            thread.join(timeout=4)
            assert not thread.is_alive(), "loopback server did not stop"
    print("A47 multipart filename assertions passed")


if __name__ == "__main__":
    main()
