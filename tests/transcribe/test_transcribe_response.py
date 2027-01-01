#!/usr/bin/env python3
"""Exercise Blood's local Whisper response boundary with a private loopback server."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import wave


MARKER = "a47-private-response-marker"


def json_body(text):
    return json.dumps({"text": text, "metadata": MARKER}).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *_args):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        self.server.calls.append((self.command, self.path))
        if self.server.calls != [("POST", "/inference")]:
            self.send_error(400)
            return False
        return True

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192 or len(self.rfile.read(size)) != size:
                raise ValueError("invalid request length")
        except (OSError, ValueError):
            self.server.bad_body = True
            self.send_error(400)
            return

        status, body = self.server.reply
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_case(binary, name, status, body, *, want=None):
    with TemporaryDirectory(prefix="term-llm-a47-response-") as temp:
        root = Path(temp)
        env = {"TERM": "dumb", "NO_COLOR": "1", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for key in (
            "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "PATH",
        ):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        with wave.open(str(root / "fixture.wav"), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\xff\x80\x00")

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            endpoint = f"http://127.0.0.1:{server.server_port}"
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env[key] = env[key.lower()] = endpoint
            config.write_text(
                "providers:\n"
                "  local_whisper:\n"
                f"    base_url: {endpoint}\n",
                encoding="utf-8",
            )
            server.reply = (status, body)
            server.calls = []
            server.bad_body = False
            thread = Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True,
            )
            thread.start()
            try:
                result = subprocess.run(
                    [str(binary), "transcribe", "fixture.wav", "--provider", "local", "--porcelain"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                )
            finally:
                server.shutdown()
                thread.join()

        assert server.calls == [("POST", "/inference")], (name, "expected exactly one local POST")
        assert not server.bad_body, (name, "incomplete or invalid request")
        assert MARKER.encode() not in result.stderr, (name, "response body leaked in diagnostics")
        assert MARKER.encode() not in result.stdout, (name, "response body leaked on stdout")
        if want is not None:
            assert result.returncode == 0, (name, result.returncode)
            assert result.stdout == want, (name, "did not return exact transcript plus one LF")
            assert result.stderr == b"", (name, "porcelain success was not quiet")
        else:
            assert result.returncode > 0, (name, result.returncode)
            assert result.stdout == b"", (name, "failure emitted stdout")
            assert result.stderr.strip(), (name, "failure had no diagnostic")
            assert b"\x1b" not in result.stderr, (name, "terminal escape leaked in diagnostics")
            if status != 200:
                assert str(status).encode() in result.stderr, (name, "diagnostic omitted HTTP status")


def main(binary):
    run_case(binary, "empty transcript", 200, json_body(""), want=b"\n")
    text = "  café\tfirst\r\nsecond\n"
    run_case(binary, "preserve transcript", 200, json_body(text), want=(text + "\n").encode("utf-8"))
    for name, status, body in (
        ("unsafe non-200 body", 503, MARKER.encode() + b"\x1b[31m\x00"),
        ("non-200 with valid transcript", 201, json_body("not a successful transcript")),
        ("truncated JSON", 200, json_body("not a complete document")[:-1]),
        ("wrong text type", 200, json_body([MARKER])),
        ("null text", 200, json_body(None)),
        ("missing text", 200, json.dumps({"metadata": MARKER}).encode("utf-8")),
        ("trailing JSON document", 200, json_body("no partial transcript") + b"\n{}"),
        ("invalid UTF-8", 200, json_body(MARKER).replace(MARKER.encode(), b"\xff", 1)),
        ("escape in transcript", 200, json_body(MARKER + "\x1b[31m")),
        ("NUL in transcript", 200, json_body(MARKER + "\x00")),
    ):
        run_case(binary, name, status, body)
    print("OK: local Whisper rejects unsafe responses and preserves valid transcripts")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]).resolve(strict=True))
