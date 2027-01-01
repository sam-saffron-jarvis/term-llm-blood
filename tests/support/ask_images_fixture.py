"""Local, synthetic boundary-test fixtures for the native A39 ask CLI."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import struct
import subprocess
import tempfile
from threading import Thread
from types import SimpleNamespace
import zlib


PNG_LIMIT = 512 * 1024
PROMPT = "Identify the colors in this synthetic A39 screenshot."
SENTINEL = "A39_FIXTURE_OK"
MODEL = "fixture"
COMPATIBLE = "fixture-openai"
_BODY_LIMIT = 1024 * 1024


def _chunk(kind, data):
    return (
        struct.pack(">I", len(data)) + kind + data
        + struct.pack(">I", zlib.crc32(data, zlib.crc32(kind)))
    )


def png(size=None, *, rgb=b"\x19\x57\xa3"):
    """Build a complete 1x1 RGB PNG; exact padding requires a 12-byte chunk header."""
    if len(rgb) != 3:
        raise ValueError("expected one RGB pixel")
    start = b"\x89PNG\r\n\x1a\n" + _chunk(
        b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    ) + _chunk(b"IDAT", zlib.compress(b"\0" + rgb))
    end = _chunk(b"IEND", b"")
    extra = 0 if size is None else size - len(start) - len(end)
    if extra == 0:
        return start + end
    if extra < 12:
        raise ValueError("padding needs space for a complete ancillary chunk")
    # Private, ancillary, safe-to-copy chunk; the third letter is reserved uppercase.
    return start + _chunk(b"paDd", b"\0" * (extra - 12)) + end


def _json(value):
    return json.dumps(value, separators=(",", ":")).encode("ascii")


@contextmanager
def fixture(binary, *, provider="ollama", stdin_max_bytes=None, inline_stdin_max_bytes=None,
            ollama_type="ollama", reject_image=False, compatible_reply=None):
    """Yield a private test case and capture all HTTP attempts in arrival order.

    attempts records (method, path); requests records (path, parsed JSON) for
    valid bodies on inference endpoints only. Both start fresh for each fixture.
    """
    binary = Path(binary)
    if not binary.is_absolute():
        raise ValueError("expected an absolute executable path")
    if provider not in ("ollama", COMPATIBLE):
        raise ValueError("expected a configured loopback provider")
    attempts = []
    requests = []

    class Peer(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def parse_request(self):
            parsed = super().parse_request()
            attempts.append((self.command, getattr(self, "path", None)))
            return parsed

        def reply(self, status, body, mime="application/json"):
            try:
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                # A deadline may have already closed the client connection.
                pass

        def do_GET(self):
            if self.path == "/api/tags":
                self.reply(200, _json({"models": [{"name": MODEL, "model": MODEL}]}))
            elif self.path == "/v1/models":
                self.reply(200, _json({"object": "list", "data": [{"id": MODEL}]}))
            else:
                self.reply(404, b"{}")

        def do_POST(self):
            if self.path not in ("/api/show", "/api/chat", "/v1/chat/completions"):
                self.reply(404, b"{}")
                return
            sizes = self.headers.get_all("Content-Length")
            try:
                size = int(sizes[0]) if sizes and len(sizes) == 1 else 0
            except ValueError:
                size = 0
            if not 0 < size <= _BODY_LIMIT:
                self.reply(413, b"{}")
                return
            try:
                raw = self.rfile.read(size)
                request = json.loads(raw)
            except (OSError, ValueError):
                self.reply(400, b"{}")
                return
            if len(raw) != size or not isinstance(request, dict):
                self.reply(400, b"{}")
                return
            if self.path == "/api/show":
                self.reply(200, _json({"capabilities": ["completion", "vision"],
                                       "model_info": {}, "details": {}}))
                return
            requests.append((self.path, request))
            if reject_image:
                # Simulate a model that rejects vision and echoes the entire input.
                self.reply(400, _json({"error": {"message": "vision not supported: " + raw.decode("ascii")}}))
                return
            if self.path == "/api/chat":
                content = _json({"model": MODEL, "done": False,
                                 "message": {"role": "assistant", "content": SENTINEL}})
                stop = _json({"model": MODEL, "done": True, "done_reason": "stop"})
                self.reply(200, content + b"\n" + stop + b"\n", "application/x-ndjson")
                return
            if compatible_reply is not None:
                body, mime = compatible_reply(request)
                self.reply(200, body, mime)
                return
            content = _json({"id": "a39", "model": MODEL, "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": SENTINEL},
                 "finish_reason": None}]})
            stop = _json({"id": "a39", "model": MODEL, "choices": [
                {"index": 0, "delta": {}, "finish_reason": "stop"}]})
            self.reply(200, b"data: " + content + b"\n\ndata: " + stop + b"\n\ndata: [DONE]\n\n",
                       "text/event-stream")

    with tempfile.TemporaryDirectory(prefix="blood-a39-") as tmp, \
            HTTPServer(("127.0.0.1", 0), Peer) as server:
        root = Path(tmp)
        url = f"http://127.0.0.1:{server.server_port}"
        env = {"TERM": "dumb", "NO_COLOR": "1", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "NO_PROXY": "127.0.0.1",
               "no_proxy": "127.0.0.1"}
        # Start with an allowlist, not the parent environment. Sink proxy-aware
        # accidental external routes locally and reject them before inference.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = url
        for var, name in {"HOME": "home", "TMPDIR": "tmp", "PATH": "bin",
                          "XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache",
                          "XDG_DATA_HOME": "data", "XDG_STATE_HOME": "state",
                          "XDG_RUNTIME_DIR": "runtime"}.items():
            directory = root / name
            directory.mkdir(mode=0o700)
            env[var] = str(directory)
        settings = root / "config" / "term-llm"
        settings.mkdir(mode=0o700)
        config = f"""default_provider: {provider}
providers:
  ollama:
    type: {ollama_type}
    model: {MODEL}
    base_url: {url}
  {COMPATIBLE}:
    type: openai_compatible
    model: {MODEL}
    base_url: {url}/v1
    api_key: synthetic-a39-key
tools:
  enabled: []
"""
        limits = [("stdin_max_bytes", stdin_max_bytes),
                  ("stdin_inline_max_bytes", inline_stdin_max_bytes)]
        limits = [f"  {key}: {int(value)}\n" for key, value in limits if value is not None]
        if limits:
            config += "ask:\n" + "".join(limits)
        (settings / "config.yaml").write_text(config, encoding="utf-8")

        def ask(*args, stdin=b"", prompt=PROMPT, no_session=True):
            argv = [str(binary), "ask", "--text", "--no-search", "--tools", "none", "--timeout", "3s"]
            if no_session:
                argv.append("--no-session")
            argv.extend(str(arg) for arg in args)
            if prompt is not None:
                argv.append(prompt)
            return subprocess.run(argv, cwd=root, env=env, input=stdin, capture_output=True,
                                  timeout=8, check=False)

        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            yield SimpleNamespace(root=root, url=url, ask=ask, requests=requests, attempts=attempts)
        finally:
            server.shutdown()
            worker.join()
