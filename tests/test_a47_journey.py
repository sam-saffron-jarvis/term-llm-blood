"""Exercise local Whisper transcription against one absolute CLI executable."""

import http.server
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import wave
from email.parser import BytesParser
from email.policy import default


FILENAME = "fixture.wav"
RESPONSE = b'{"text":"fixture transcript"}'
MAX_BODY = 64 * 1024


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 4

    def log_message(self, *_args):
        pass

    def parse_request(self):
        parsed = super().parse_request()
        self.hit = [self.command, self.path if parsed else None, False]
        self.server.hits.append(self.hit)
        return parsed

    def do_CONNECT(self):
        self.send_error(403)

    def read_exact(self, size):
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError("incomplete body")
        return data

    def read_line(self):
        line = self.rfile.readline(128)
        if not line.endswith(b"\r\n"):
            raise ValueError("invalid chunk line")
        return line[:-2]

    def read_body(self):
        encodings = self.headers.get_all("Transfer-Encoding", [])
        lengths = self.headers.get_all("Content-Length", [])
        if not encodings:
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,5}", lengths[0]):
                raise ValueError("invalid Content-Length")
            size = int(lengths[0])
            if not 0 < size <= MAX_BODY:
                raise ValueError("invalid body size")
            return self.read_exact(size)
        if lengths or [value.lower() for value in encodings] != ["chunked"]:
            raise ValueError("unexpected transfer coding")

        body = bytearray()
        while True:
            size_text = self.read_line().split(b";", 1)[0]
            if not re.fullmatch(rb"[0-9a-fA-F]{1,8}", size_text):
                raise ValueError("invalid chunk size")
            size = int(size_text, 16)
            if size == 0:
                for _ in range(16):
                    if not self.read_line():
                        return bytes(body)
                raise ValueError("too many trailer lines")
            if len(body) + size > MAX_BODY:
                raise ValueError("body exceeds fixture limit")
            body.extend(self.read_exact(size))
            if self.read_exact(2) != b"\r\n":
                raise ValueError("missing chunk terminator")

    def valid_multipart(self, body):
        types = self.headers.get_all("Content-Type", [])
        if len(types) != 1:
            return False
        envelope = b"Content-Type: " + types[0].encode("ascii") + b"\r\n\r\n"
        message = BytesParser(policy=default).parsebytes(envelope + body)
        if message.get_content_type() != "multipart/form-data" or message.defects:
            return False
        fields = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="Content-Disposition")
            if part.defects or part.get_content_disposition() != "form-data" or name in fields:
                return False
            if name == "file" and part.get_content_type() != "application/octet-stream":
                return False
            fields[name] = (part.get_filename(), part.get_payload(decode=True))
        return fields == {
            "file": (FILENAME, self.server.fixture),
            "model": (None, b"whisper-1"),
            "response_format": (None, b"json"),
            "language": (None, b"en"),
        }

    def do_POST(self):
        if self.path != "/inference" or "Authorization" in self.headers:
            self.send_error(403)
            return
        try:
            valid = self.valid_multipart(self.read_body())
        except (OSError, ValueError):
            valid = False
        if not valid:
            self.send_error(422)
            return
        self.hit[2] = True
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(RESPONSE)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(RESPONSE)


def journey(executable):
    with tempfile.TemporaryDirectory(prefix="a47-journey-") as temp:
        root = Path(temp)
        dirs = {
            "HOME": root / "home",
            "XDG_CONFIG_HOME": root / "config",
            "XDG_DATA_HOME": root / "data",
            "XDG_CACHE_HOME": root / "cache",
            "XDG_STATE_HOME": root / "state",
            "XDG_RUNTIME_DIR": root / "runtime",
            "TMPDIR": root / "tmp",
            "PATH": root / "empty-bin",
        }
        for path in dirs.values():
            path.mkdir(mode=0o700)
        config_dir = dirs["XDG_CONFIG_HOME"] / "term-llm"
        config_dir.mkdir()
        wav_path = root / FILENAME
        with wave.open(str(wav_path), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\xff\x80\x7f\xaa\x55\x00\x80" * 4000)

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.fixture = wav_path.read_bytes()
            server.hits = []
            endpoint = f"http://127.0.0.1:{server.server_port}"
            (config_dir / "config.yaml").write_text(
                f"providers:\n  local_whisper:\n    base_url: {endpoint}\n", encoding="utf-8"
            )
            env = {key: str(path) for key, path in dirs.items()}
            env.update(TERM_LLM_SKIP_UPDATE_CHECK="1", TERM="dumb", LC_ALL="C.UTF-8")
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env[name] = env[name.lower()] = endpoint

            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                result = subprocess.run(
                    [executable, "transcribe", FILENAME, "--provider", "local",
                     "--language", "en", "--porcelain"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=20, check=False,
                )
                assert result.returncode == 0, f"transcribe exited {result.returncode}: {result.stderr!r}"
                assert server.hits == [["POST", "/inference", True]], server.hits
                assert result.stdout == b"fixture transcript\n", result.stdout
                assert result.stderr == b"", result.stderr
            finally:
                server.shutdown()
                worker.join(timeout=2)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/executable")
    journey(sys.argv[1])
