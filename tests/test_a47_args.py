#!/usr/bin/env python3
"""Blood A47 transcribe argv contract; invoke with one absolute CLI path."""

from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import wave


TRANSCRIPT = b"fixture transcript\n"


class WhisperHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(2)
        self.server.connections += 1
        super().setup()

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/inference" or not 0 < size <= 16384:
            self.send_error(400)
            return
        content_type = self.headers.get("Content-Type", "").encode("ascii")
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type + b"\r\n\r\n" + self.rfile.read(size)
        )
        if message.get_content_type() != "multipart/form-data" or not message.is_multipart():
            self.send_error(400)
            return
        parts = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name or name in parts:
                self.send_error(400)
                return
            parts[name] = (part.get_filename(), part.get_payload(decode=True))
        self.server.posts.append(parts)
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


def check(binary, root, server):
    env = {
        key: str(root / name) for key, name in (
            ("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
            ("XDG_CACHE_HOME", "cache"), ("XDG_DATA_HOME", "data"),
            ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
            ("TMPDIR", "tmp"), ("PATH", "empty-bin"),
        )
    }
    for directory in env.values():
        Path(directory).mkdir(mode=0o700)
    proxy = f"http://127.0.0.1:{server.server_port}"
    env.update(
        LC_ALL="C.UTF-8", TERM="dumb", NO_COLOR="1", TERM_LLM_SKIP_UPDATE_CHECK="1",
        TMP=env["TMPDIR"], TEMP=env["TMPDIR"],
        HTTP_PROXY=proxy, HTTPS_PROXY=proxy, ALL_PROXY=proxy,
        http_proxy=proxy, https_proxy=proxy, all_proxy=proxy,
    )
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir()
    wav_buffer = BytesIO()
    with wave.open(wav_buffer, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\xff\x7f\x01")
    audio = wav_buffer.getvalue()
    file = "fixture.WaV"
    literal = "--help.WaV"
    for name in (file, literal):
        (root / name).write_bytes(audio)

    def run(*args):
        return subprocess.run(
            [str(binary), *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=12,
        )

    def rejected(label, *args):
        before = (server.connections, len(server.posts))
        proc = run(*args)
        assert proc.returncode > 0, (label, proc.returncode, proc.stdout[:300], proc.stderr[:300])
        assert not proc.stdout and proc.stderr.strip(), (label, proc.stdout[:300], proc.stderr[:300])
        assert (server.connections, len(server.posts)) == before, label
        return proc

    # A real transcribe invocation fails on this config. All help routes must
    # still work with the same malformed config and without dialing the fixture.
    config.write_text("transcription: [\n", encoding="utf-8")
    help_output = None
    for args in (("help", "transcribe"), ("transcribe", "--help"), ("transcribe", "-h")):
        proc = run(*args)
        assert proc.returncode == 0, (args, proc.returncode, proc.stderr[:300])
        assert not proc.stderr, (args, proc.stderr[:300])
        assert b"transcribe <file>" in proc.stdout and b"--language" in proc.stdout, args
        if help_output is None:
            help_output = proc.stdout
        assert proc.stdout == help_output, args
    assert (server.connections, len(server.posts)) == (0, 0)
    rejected("malformed config control", "transcribe", file, "--provider=local", "--porcelain")

    config.write_text(
        "transcription:\n"
        "  provider: local\n"
        "  model: configured-model\n"
        "providers:\n"
        "  local_whisper:\n"
        f"    base_url: {proxy}\n",
        encoding="utf-8",
    )
    rejected("unsupported global flag", "--porcelain", "transcribe", file)
    session_path = root / "a47-session-path-canary"
    denied = rejected("unsupported global session path", f"--session-db={session_path}", "transcribe", file)
    assert b"unsupported global flag for transcribe" in denied.stderr
    assert b"a47-session-path-canary" not in denied.stderr and not session_path.exists()
    rejected("invalid inherited boolean", "--no-session=perhaps", "transcribe", file)
    for label, args in (
        ("no operand", ()),
        ("extra operand", (file, file)),
        ("unknown flag", (file, "--unknown-a47")),
        ("invalid porcelain", (file, "--porcelain=perhaps")),
        ("invalid help", (file, "--help=perhaps")),
        ("missing detached value", (file, "--language")),
        ("help-looking invalid provider value", (file, "--provider", "--help")),
        ("literal help token is not help", ("--", "--help")),
        ("dash filename without delimiter", (literal,)),
        ("flags after delimiter are extra operands", ("--", literal, "--porcelain")),
    ):
        rejected(label, "transcribe", *args)

    def accepted(label, args, filename, model, *, language=None, stderr=b""):
        before = (server.connections, len(server.posts))
        proc = run(*args)
        assert proc.returncode == 0, (label, proc.returncode, proc.stderr[:300])
        assert proc.stdout == TRANSCRIPT and proc.stderr == stderr, (label, proc.stdout, proc.stderr)
        assert (server.connections, len(server.posts)) == (before[0] + 1, before[1] + 1), label
        expected = {
            "file": (filename, audio),
            "model": (None, model),
            "response_format": (None, b"json"),
        }
        if language is not None:
            expected["language"] = (None, language)
        assert server.posts[-1] == expected, (label, server.posts[-1])

    accepted("flags around operand and detached help-looking language", (
        "--no-session", "transcribe", "--model", "other-model", file,
        "--provider=local", "--language", "--help", "--porcelain", "--timestamps=true",
    ), file, b"other-model", language=b"--help")
    accepted("explicit false booleans are not help or porcelain", (
        "transcribe", "--help=false", file, "--porcelain=false", "--language=ja",
    ), file, b"configured-model", language=b"ja", stderr=b"Transcribing fixture.WaV (audio/wav)...\n")
    accepted("literal dash-prefixed audio filename", (
        "transcribe", "--porcelain", "--", literal,
    ), literal, b"configured-model")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="a47-args-") as work, loopback() as server:
        check(Path(sys.argv[1]).resolve(strict=True), Path(work), server)
    print("OK: transcribe help, errors, interspersed flags, and literal operands")
