#!/usr/bin/env python3
"""A47: exercise an explicit named transcription route and fail-closed variants."""

from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import wave


TOKEN = "a47-custom-fixture-token"
LOCAL_TOKEN = "a47-unselected-fixture-token"
ENDPOINT = "/fixture/v1/audio/transcriptions"
TRANSCRIPT = "Café synthétique.\nDeuxième ligne."


def fixture_handler(requests):
    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def parse_request(self):
            if not super().parse_request():
                return False
            # Record any method or path, including attempted proxy requests.
            self.record = {
                "method": self.command,
                "path": self.path,
                "authorization": self.headers.get_all("Authorization"),
            }
            requests.append(self.record)
            return True

        def do_POST(self):
            if self.path != ENDPOINT:
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", ""))
                content_type = self.headers.get("Content-Type", "")
                if not 0 < size <= 16384 or not content_type.startswith("multipart/form-data;"):
                    raise ValueError("invalid multipart envelope")
                body = self.rfile.read(size)
                message = BytesParser(policy=policy.default).parsebytes(
                    f"Content-Type: {content_type}\r\n\r\n".encode("ascii") + body
                )
                if len(body) != size or not message.is_multipart() or message.defects:
                    raise ValueError("invalid multipart body")
                self.record["parts"] = [
                    (part.get_param("name", header="content-disposition"),
                     part.get_filename(), part.get_payload(decode=True))
                    for part in message.iter_parts()
                ]
            except ValueError:
                self.send_error(400)
                return
            payload = json.dumps({"text": TRANSCRIPT}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    return Handler


def exercise(exe, root, server, requests):
    base = f"http://127.0.0.1:{server.server_port}"
    env = {"LC_ALL": "C.UTF-8", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for variable in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                     "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "PATH"):
        directory = root / variable.lower()
        directory.mkdir(mode=0o700)
        env[variable] = str(directory)
    for variable in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[variable] = base
        env[variable.lower()] = base

    config_dir = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
    config_dir.mkdir(mode=0o700)
    config = config_dir / "config.yaml"
    cwd = root / "workspace"
    cwd.mkdir(mode=0o700)
    audio = cwd / "fixture.wav"
    with wave.open(str(audio), "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(b"\x00\x00\xff\x7f\x00\x80")

    def invoke(kind, key):
        config.write_text(
            "transcription:\n"
            "  provider: local\n"
            "providers:\n"
            "  local_whisper:\n"
            f"    url: {base}/unselected\n"
            f"    api_key: {LOCAL_TOKEN}\n"
            "  fixture_custom:\n"
            f"    type: {kind}\n"
            f"    base_url: {base}/fixture/v1/\n"
            + (f"    api_key: {key}\n" if key is not None else ""),
            encoding="utf-8",
        )
        return subprocess.run(
            [str(exe), "transcribe", audio.name, "--provider", "fixture_custom",
             "--language", "fr", "--porcelain"],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )

    result = invoke("openai_compatible", TOKEN)
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stdout == (TRANSCRIPT + "\n").encode(), result.stdout
    assert result.stderr == b"", result.stderr
    assert requests == [{
        "method": "POST",
        "path": ENDPOINT,
        "authorization": [f"Bearer {TOKEN}"],
        "parts": [("file", audio.name, audio.read_bytes()),
                  ("model", None, b"whisper-1"),
                  ("response_format", None, b"json"),
                  ("language", None, b"fr")],
    }], requests

    for label, kind, key in (("missing key", "openai_compatible", None),
                             ("unsupported type", "anthropic", TOKEN)):
        result = invoke(kind, key)
        assert result.returncode != 0, (label, result.stdout, result.stderr)
        assert result.stdout == b"" and result.stderr.strip(), (label, result)
        for private in (TOKEN, LOCAL_TOKEN, base):
            assert private.encode() not in result.stderr, (label, "disclosed fixture data")
        assert len(requests) == 1, (label, "unexpected HTTP request")


def main(exe):
    requests = []
    with tempfile.TemporaryDirectory(prefix="a47-custom-") as tmp:
        with HTTPServer(("127.0.0.1", 0), fixture_handler(requests)) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                exercise(exe, Path(tmp).resolve(), server, requests)
            finally:
                server.shutdown()
                thread.join()
    assert len(requests) == 1, "unexpected extra HTTP request"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_transcribe_custom.py /absolute/executable")
    main(Path(sys.argv[1]))
    print("OK: named transcription override, multipart bearer and fail-closed routes")
