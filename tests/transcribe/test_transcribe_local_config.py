#!/usr/bin/env python3
"""Run with one absolute Blood CLI path: local transcription config and output."""

from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import wave


BINARY = None
TRANSCRIPT = "  café fixture\nsecond line  "


class FixtureServer(HTTPServer):
    def __init__(self, trap=False):
        super().__init__(("127.0.0.1", 0), Handler)
        self.trap = trap
        self.connections = 0
        self.uploads = []

    def get_request(self):
        conn, address = super().get_request()
        self.connections += 1
        conn.settimeout(2)
        return conn, address

    @property
    def root(self):
        return f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.send_error(403)

    def do_POST(self):
        if self.server.trap or not self.path.startswith("/"):
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 32768 or self.headers.get("Transfer-Encoding"):
                raise ValueError("unexpected fixture framing")
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError("incomplete fixture upload")
            content_type = self.headers.get("Content-Type", "")
            message = BytesParser(policy=default).parsebytes(
                f"Content-Type: {content_type}\r\n\r\n".encode("ascii") + body
            )
            if (message.get_content_type() != "multipart/form-data"
                    or not message.is_multipart() or message.defects):
                raise ValueError("invalid fixture multipart")
            parts = [
                (part.get_param("name", header="Content-Disposition"),
                 part.get_filename(), part.get_payload(decode=True))
                for part in message.iter_parts()
            ]
        except (OSError, ValueError):
            self.send_error(400)
            return

        self.server.uploads.append((self.path, self.headers.get_all("Authorization"), parts))
        reply = json.dumps({"text": TRANSCRIPT}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


class LocalConfigTest(unittest.TestCase):
    def start_server(self, *, trap=False):
        server = FixtureServer(trap=trap)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.addCleanup(server.server_close)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        return server

    def test_local_route_and_model_precedence(self):
        temp = tempfile.TemporaryDirectory(prefix="blood-a47-local-config-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        env = {"TERM_LLM_SKIP_UPDATE_CHECK": "1", "LC_ALL": "C.UTF-8"}
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "PATH"):
            private = root / key.lower()
            private.mkdir(mode=0o700)
            env[key] = str(private)

        target = self.start_server()
        trap = self.start_server(trap=True)
        for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[proxy] = trap.root
            env[proxy.lower()] = trap.root

        def config(endpoint_lines, model_line=""):
            return (
                "transcription:\n"
                "  provider: local\n"
                f"{model_line}"
                "providers:\n"
                "  local_whisper:\n"
                "    model: unrelated-provider-model\n"
                "    api_key: synthetic-local-key-not-for-upload\n"
                f"{endpoint_lines}"
            )

        # An implementation ignoring --config must never reach the real fixture.
        decoy = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        decoy.parent.mkdir()
        decoy.write_text(config(f"    base_url: {trap.root}/decoy/\n"), encoding="utf-8")
        explicit = root / "explicit.yaml"
        audio = Path("audio") / "sample.WAV"
        (root / audio.parent).mkdir()
        with wave.open(str(root / audio), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x80\xff\x7f" * 8)
        audio_bytes = (root / audio).read_bytes()

        for label, use_url, model, flags, expected_model in (
            ("default model", True, "", (), b"whisper-1"),
            ("configured model", True, "  model: config-whisper\n", (), b"config-whisper"),
            ("explicit model", True, "  model: config-whisper\n",
             ("--model", " flag-whisper "), b"flag-whisper"),
            ("base URL and blank model", False, "  model: config-whisper\n",
             ("--model= ",), b"config-whisper"),
        ):
            with self.subTest(case=label):
                if use_url:
                    endpoints = (f"    url: {target.root}/speech/v2///\n"
                                 f"    base_url: {trap.root}/must-not-be-selected\n")
                    expected_path = "/speech/v2/inference"
                else:
                    endpoints = f"    base_url: {target.root}/\n"
                    expected_path = "/inference"
                explicit.write_text(config(endpoints, model), encoding="utf-8")
                start = len(target.uploads)
                connects = target.connections
                result = subprocess.run(
                    [str(BINARY), "--config", str(explicit), "transcribe", str(audio),
                     "--language=   ", *flags],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=6,
                )
                self.assertEqual(trap.connections, 0, "unexpected connection to alternate endpoint/proxy")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, (TRANSCRIPT + "\n").encode("utf-8"))
                self.assertEqual(result.stderr, b"Transcribing sample.WAV (audio/wav)...\n")
                self.assertEqual(target.connections - connects, 1)
                uploads = target.uploads[start:]
                self.assertEqual(len(uploads), 1, "expected exactly one multipart upload")
                path, auth, parts = uploads[0]
                self.assertEqual(path, expected_path)
                self.assertIsNone(auth, "local Whisper upload must not include Authorization")
                self.assertCountEqual(parts, [
                    ("file", audio.name, audio_bytes),
                    ("model", None, expected_model),
                    ("response_format", None, b"json"),
                ])


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/executable")
    BINARY = Path(sys.argv.pop())
    unittest.main()
