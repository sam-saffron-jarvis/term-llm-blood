#!/usr/bin/env python3
"""Blood transcription size boundaries; pass one absolute binary path."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import select
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread


AUDIO_LIMIT = 8 * 1024 * 1024
REPLY_LIMIT = 1024 * 1024
PCM = b"\x00\x80\xff\x7f"
TRANSCRIPT = b"a47-fixture-limit-marker"
JSON_REPLY = b'{"text":"' + TRANSCRIPT + b'"}'
# The prefix at the limit is valid JSON: clipping must not accidentally succeed.
AT_LIMIT = JSON_REPLY.ljust(REPLY_LIMIT, b" ")
OVER_LIMIT = AT_LIMIT + b" "


def wav_header(pcm_size):
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + pcm_size, b"WAVE", b"fmt ",
        16, 1, 1, 8000, 16000, 2, 16, b"data", pcm_size,
    )


WAV = wav_header(len(PCM)) + PCM
FULL_PCM_SIZE = AUDIO_LIMIT - len(wav_header(0))
FULL_WAV = wav_header(FULL_PCM_SIZE) + PCM * (FULL_PCM_SIZE // len(PCM))


class FixtureServer(HTTPServer):
    def get_request(self):
        request, address = super().get_request()
        self.connections += 1
        return request, address


class Handler(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *_args):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        self.server.calls.append((self.command, self.path))
        return True

    def do_POST(self):
        payload = self.server.payload
        length = self.headers.get("Content-Length", "")
        if (
            self.path != "/inference" or payload is None
            or not length.isascii() or not length.isdecimal() or len(length) > 8
            or not 0 < int(length) <= len(self.server.audio) + 16384
            or self.headers.get_content_type() != "multipart/form-data"
        ):
            self.send_error(400)
            return
        # Check the file part without converting arbitrary PCM to text.
        body = self.rfile.read(int(length))
        head, separator, parts = body.partition(b"\r\n\r\n")
        boundary = self.headers.get_boundary().encode("ascii")
        if (len(body) != int(length) or not separator or
                b'name="file"; filename="fixture.wav"' not in head or
                not parts.startswith(self.server.audio + b"\r\n--" + boundary + b"\r\n")):
            self.send_error(400)
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Connection", "close")
            if self.server.advertised:
                self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.server.replied = True
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            # An oversized reply can be rejected before its body is sent.
            if len(payload) <= REPLY_LIMIT:
                raise


def run_case(binary, name, payload, *, advertised=False, wav=WAV):
    with TemporaryDirectory(prefix="term-llm-a47-limits-") as temp:
        root = Path(temp)
        env = {
            "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key in (
            "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "PATH",
        ):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        audio = root / "fixture.wav"
        if payload is None:
            # Sparse PCM with one trailing byte after the declared RIFF data.
            with audio.open("wb") as out:
                out.write(wav_header(AUDIO_LIMIT - len(wav_header(0))))
                out.truncate(AUDIO_LIMIT + 1)
        else:
            audio.write_bytes(wav)

        with FixtureServer(("127.0.0.1", 0), Handler) as server:
            endpoint = f"http://127.0.0.1:{server.server_port}"
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env[key] = env[key.lower()] = endpoint
            config.write_text(
                "transcription:\n  provider: local\n"
                f"providers:\n  local_whisper:\n    base_url: {endpoint}\n",
                encoding="utf-8",
            )
            server.calls = []
            server.connections = 0
            server.payload = payload
            server.audio = wav
            server.advertised = advertised
            server.replied = False
            stop = Event()
            server.timeout = 0.05

            def serve():
                while not stop.is_set():
                    server.handle_request()

            thread = Thread(target=serve, daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    [str(binary), "transcribe", audio.name, "--porcelain"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=15,
                )
            finally:
                stop.set()
                thread.join(timeout=3)
            assert not thread.is_alive(), (name, "fixture handler did not stop")
            assert not select.select([server.socket], [], [], 0)[0], (
                name, "unexpected connection left pending",
            )

        if payload is None:
            assert server.connections == 0, (name, server.connections, server.calls)
        else:
            assert server.connections == 1, (name, server.connections)
            assert server.calls == [("POST", "/inference")], (name, server.calls)
            assert server.replied, (name, "fixture did not send an HTTP 200")
        if payload in (AT_LIMIT, JSON_REPLY):
            assert result.returncode == 0, (name, result.returncode, result.stderr)
            assert result.stdout == TRANSCRIPT + b"\n", (name, "unexpected transcript")
            assert result.stderr == b"", (name, result.stderr)
        else:
            assert result.returncode > 0, (name, result.returncode)
            assert result.stdout == b"", (name, "partial or clipped transcript")
            assert any(
                word in result.stderr.lower()
                for word in (b"limit", b"large", b"size", b"exceed", b"mib")
            ), (name, "missing size diagnostic", result.stderr)
            assert TRANSCRIPT not in result.stderr, (name, "diagnostic leaked response")


def main(binary):
    run_case(binary, "advertised response exactly at limit", AT_LIMIT, advertised=True)
    run_case(binary, "close-delimited response exactly at limit", AT_LIMIT)
    assert len(FULL_WAV) == AUDIO_LIMIT
    run_case(binary, "audio exactly at limit", JSON_REPLY, advertised=True, wav=FULL_WAV)
    run_case(binary, "audio past limit", None)
    run_case(binary, "advertised reply past limit", OVER_LIMIT, advertised=True)
    run_case(binary, "close-delimited reply past limit", OVER_LIMIT)
    print("OK: transcription enforces audio and response size limits")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/blood-cli")
    main(Path(sys.argv[1]).resolve(strict=True))
