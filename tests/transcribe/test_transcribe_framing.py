#!/usr/bin/env python3
"""Transcribe HTTP framing; run with python3 -B tests/transcribe/test_transcribe_framing.py /path/to/exe."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import wave


TRANSCRIPT = "  café 雪\n\nsecond line 🙂\n"
TRUNCATED_MARKER = "unexpected-partial-transcript"
CHUNKED_JSON = json.dumps({"text": TRANSCRIPT}, ensure_ascii=False).encode("utf-8")
# Deliberately valid JSON: decoding the bytes without checking Content-Length
# would incorrectly report success, unlike an already malformed JSON prefix.
SHORT_JSON = json.dumps({"text": TRUNCATED_MARKER}).encode("ascii")


class WhisperHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 2

    def log_message(self, *_args):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        self.server.calls.append((self.command, self.path))
        return True

    def do_POST(self):
        headers = self.headers
        length = headers.get("Content-Length", "")
        if (
            self.path != "/inference"
            or headers.get("Authorization") is not None
            or not headers.get("Content-Type", "").startswith("multipart/form-data;")
            or not length.isdecimal()
            or not 0 < int(length) <= 8192
        ):
            self.send_error(400)
            return
        if len(self.rfile.read(int(length))) != int(length):
            self.send_error(400)
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Connection", "close")
        if self.server.framing != "short-length":
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            # Split multibyte UTF-8 and JSON escapes at HTTP chunk boundaries,
            # independently of how the OS coalesces socket writes.
            for octet in CHUNKED_JSON:
                self.wfile.write(b"1\r\n" + bytes((octet,)) + b"\r\n")
            self.wfile.write(b"0\r\n")
            if self.server.framing == "chunked":
                self.wfile.write(b"\r\n")
        else:
            self.send_header("Content-Length", str(len(SHORT_JSON) + 7))
            self.end_headers()
            self.wfile.write(SHORT_JSON)
        self.wfile.flush()
        self.close_connection = True
        self.server.replies += 1


def run_case(executable, *, framing):
    with TemporaryDirectory(prefix="term-llm-a47-framing-") as temp:
        root = Path(temp)
        env = {"TERM": "dumb", "NO_COLOR": "1", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for key in (
            "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "PATH",
        ):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)

        config_dir = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        config_dir.mkdir(mode=0o700)
        with wave.open(str(root / "fixture.wav"), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x00\xff\x80\x00")

        with HTTPServer(("127.0.0.1", 0), WhisperHandler) as server:
            server.calls = []
            server.replies = 0
            server.framing = framing
            endpoint = f"http://127.0.0.1:{server.server_port}"
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env[key] = endpoint
            (config_dir / "config.yaml").write_text(
                f"providers:\n  local_whisper:\n    base_url: {endpoint}\n",
                encoding="utf-8",
            )
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    [str(executable), "transcribe", "fixture.wav", "--provider", "local", "--porcelain"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                )
            finally:
                server.shutdown()
                thread.join(timeout=3)
                assert not thread.is_alive(), "fixture did not stop"

    case = framing
    assert server.calls == [("POST", "/inference")], (case, server.calls)
    assert server.replies == 1, (case, "fixture did not complete its write")
    if framing == "chunked":
        assert result.returncode == 0, (case, result.returncode, result.stderr)
        assert result.stdout == TRANSCRIPT.encode("utf-8") + b"\n", (case, result.stdout)
        assert result.stderr == b"", (case, result.stderr)
    else:
        assert result.returncode > 0, (case, result.returncode)
        assert result.stdout == b"", (case, result.stdout)
        assert b"malformed transcription HTTP response" in result.stderr
        assert TRUNCATED_MARKER.encode("ascii") not in result.stderr and b"second line" not in result.stderr, (
            case, "missing diagnostic or leaked body",
        )


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit("usage: test_transcribe_framing.py /absolute/path/to/executable")
    binary = Path(sys.argv[1]).resolve(strict=True)
    for framing in ("chunked", "short-chunked", "short-length"):
        run_case(binary, framing=framing)
    print("OK: transcribe preserves chunked Unicode and rejects both forms of premature EOF")
