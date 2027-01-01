#!/usr/bin/env python3
"""Run: python3 -B tests/transcribe/test_transcribe_timeout.py /absolute/path/to/blood-term-llm."""

from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import wave


RESPONSE_MARKER = b"a47-private-response-marker"
AUDIO_MARKER = b"a47-private-audio-marker"
PARTIAL_REPLY = b'{"text":"' + RESPONSE_MARKER + b'"}'
WATCHDOG = 30


class StalledReply(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 3

    def log_message(self, *_args):
        pass

    def do_POST(self):
        content_type = self.headers.get("Content-Type", "")
        length = int(self.headers.get("Content-Length", "0"))
        if (
            self.path != "/inference"
            or self.headers.get("Authorization") is not None
            or not content_type.startswith("multipart/form-data;")
            or not 0 < length <= 16 * 1024
        ):
            self.send_error(400)
            return
        upload = self.rfile.read(length)
        msg = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + upload
        )
        files = [
            part for part in msg.iter_parts()
            if part.get_param("name", header="Content-Disposition") == "file"
        ]
        if (
            len(upload) != length
            or len(files) != 1
            or files[0].get_filename() != "fixture.wav"
            or files[0].get_payload(decode=True) != self.server.wav
        ):
            self.send_error(422)
            return

        # The prefix is already parseable JSON, but the promised body is still
        # incomplete. Do not send the remaining byte or EOF while the CLI runs.
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(PARTIAL_REPLY) + 1))
        self.end_headers()
        self.wfile.write(PARTIAL_REPLY)
        self.wfile.flush()
        self.server.sent_at = monotonic()
        self.server.teardown.wait(WATCHDOG + 5)
        self.close_connection = True


def main(binary):
    with TemporaryDirectory(prefix="term-llm-a47-timeout-") as temp:
        root = Path(temp)
        env = {
            "TERM": "dumb",
            "NO_COLOR": "1",
            "LANG": "C.UTF-8",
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

        pcm = b"\x00\xff" + AUDIO_MARKER
        with io.BytesIO() as output:
            with wave.open(output, "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(pcm + b"\0" * (len(pcm) % 2))
            fixture = output.getvalue()
        audio = root / "fixture.wav"
        audio.write_bytes(fixture)

        with HTTPServer(("127.0.0.1", 0), StalledReply) as server:
            endpoint = f"http://127.0.0.1:{server.server_port}"
            env.update(HTTP_PROXY=endpoint, HTTPS_PROXY=endpoint, ALL_PROXY=endpoint)
            config.write_text(
                "providers:\n  local_whisper:\n"
                f"    base_url: {endpoint}\n",
                encoding="utf-8",
            )
            server.wav = fixture
            server.sent_at = None
            server.teardown = Event()
            server.timeout = 0.1

            def serve():
                while not server.teardown.is_set():
                    server.handle_request()

            # HTTPServer is already bound and listening before the child starts.
            thread = Thread(target=serve, daemon=True)
            thread.start()
            try:
                start = monotonic()
                result = subprocess.run(
                    [str(binary), "transcribe", str(audio), "--provider", "local", "--porcelain"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=WATCHDOG,
                )
                end = monotonic()
            except subprocess.TimeoutExpired:
                raise AssertionError("subprocess watchdog fired before the CLI timed out") from None
            finally:
                server.teardown.set()
                thread.join(timeout=5)
                assert not thread.is_alive(), "loopback fixture did not stop"

            assert server.sent_at is not None, "no verified WAV POST and flushed reply prefix"
            assert end - server.sent_at >= 7, "CLI did not wait on the incomplete reply"
            assert 9 <= end - start < 25, "CLI did not exit near its 10 s deadline"
            assert result.returncode > 0, "CLI did not report timeout failure"
            assert result.stdout == b"", "CLI emitted a partial transcript"
            stderr = result.stderr.lower()
            assert b"timed out" in stderr or b"timeout" in stderr, "no CLI timeout diagnostic"
            for marker in (RESPONSE_MARKER, AUDIO_MARKER, endpoint.encode(), str(root).encode()):
                assert marker.lower() not in stderr, "timeout diagnostic leaked fixture data"
    print("OK: transcribe times out on a stalled response body without leaking fixture data")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]).resolve(strict=True))
