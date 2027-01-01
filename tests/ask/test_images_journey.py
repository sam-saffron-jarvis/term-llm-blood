"""A39 g38: send literal-file and piped PNGs through the same Ollama journey."""

import base64
import binascii
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import zlib


NATIVE = "/api/chat"
COMPAT = "/v1/chat/completions"
PNG_URL = "data:image/png;base64,"
MODEL = "fixture"
PROMPT = 'A39 screenshot: What color is the "upper-left" pixel?'
REPLY = "A39_PNG_RECEIVED"


def tiny_png():
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    # Two RGB scanlines, each with a filter byte and two distinct pixels.
    pixels = b"\x00\xff\x00\x00\x00\xff\x00\x00\x00\x00\xff\xff\xff\x00"
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def json_bytes(obj):
    return json.dumps(obj).encode("ascii")


def inference_reply(endpoint):
    if endpoint == NATIVE:
        first = {"model": MODEL, "message": {"role": "assistant", "content": REPLY}, "done": False}
        last = {"model": MODEL, "message": {"role": "assistant", "content": ""},
                "done": True, "done_reason": "stop", "prompt_eval_count": 1, "eval_count": 1}
        return "application/x-ndjson", (json_bytes(first) + b"\n", json_bytes(last) + b"\n")

    header = {"id": "a39-fixture", "model": MODEL, "object": "chat.completion.chunk"}
    first = dict(header, choices=[{"index": 0, "finish_reason": None,
                                   "delta": {"role": "assistant", "content": REPLY}}])
    last = dict(header, choices=[{"index": 0, "finish_reason": "stop", "delta": {}}])
    return "text/event-stream", (b"data: " + json_bytes(first) + b"\n\n",
                                 b"data: " + json_bytes(last) + b"\n\n", b"data: [DONE]\n\n")


class OllamaFixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def reply(self, mime, chunks):
        with suppress(BrokenPipeError, ConnectionResetError, TimeoutError):
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(sum(map(len, chunks))))
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()

    def reply_json(self, obj):
        self.reply("application/json", (json_bytes(obj),))

    def do_GET(self):
        if self.path == "/api/tags":
            self.reply_json({"models": [{"name": MODEL, "model": MODEL, "details": {}}]})
        elif self.path == "/v1/models":
            self.reply_json({"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path not in (NATIVE, COMPAT, "/api/show"):
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", ""))
            raw = self.rfile.read(size) if 0 < size <= 1024 * 1024 else b""
            body = json.loads(raw) if len(raw) == size else None
        except (TimeoutError, ConnectionResetError, ValueError):
            body = None
        if self.path == "/api/show":
            self.reply_json({"capabilities": ["completion", "vision"], "model_info": {}, "details": {}})
            return
        self.server.inferences.append((self.path, body))
        self.reply(*inference_reply(self.path))


def check_inference(source, endpoint, body, png):
    assert isinstance(body, dict), f"{source}: inference body was not a complete JSON object"
    assert body.get("model") == MODEL, f"{source}: wrong model"
    assert body.get("stream") is True, f"{source}: expected streaming inference"
    messages = body.get("messages")
    assert isinstance(messages, list) and all(isinstance(m, dict) for m in messages), (
        f"{source}: missing message list"
    )
    users = [m for m in messages if m.get("role") == "user"]
    assert len(users) == 1, f"{source}: expected exactly one user turn"
    for message in messages:
        if message.get("role") != "user":
            assert not message.get("images"), f"{source}: image on a non-user turn"
            content = message.get("content")
            if isinstance(content, list):
                assert all(isinstance(p, dict) and p.get("type") == "text" for p in content), (
                    f"{source}: non-text part on a non-user turn"
                )

    user = users[0]
    content = user.get("content")
    if endpoint == NATIVE:
        assert content == PROMPT, f"{source}: native user text changed or included attachment data"
        images = user.get("images")
        assert isinstance(images, list) and len(images) == 1, (
            f"{source}: expected one native Ollama image"
        )
        encoded = images[0]
    else:
        assert endpoint == COMPAT, f"{source}: unexpected inference endpoint"
        assert "images" not in user, f"{source}: native images key on the compatibility wire"
        assert isinstance(content, list) and len(content) == 2, (
            f"{source}: expected one text part and one image_url part"
        )
        assert all(isinstance(p, dict) for p in content), f"{source}: malformed content parts"
        text = [p.get("text") for p in content if p.get("type") == "text"]
        urls = [p.get("image_url") for p in content if p.get("type") == "image_url"]
        assert text == [PROMPT], f"{source}: compatibility user text changed or included attachment data"
        assert len(urls) == 1 and isinstance(urls[0], dict), f"{source}: missing structured image URL"
        url = urls[0].get("url")
        assert isinstance(url, str) and url.startswith(PNG_URL), f"{source}: image URL is not a PNG data URI"
        encoded = url[len(PNG_URL):]

    assert isinstance(encoded, str), f"{source}: image field was not base64 text"
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise AssertionError(f"{source}: image had invalid base64") from None
    assert base64.b64encode(decoded).decode("ascii") == encoded, f"{source}: noncanonical image base64"
    assert decoded == png, f"{source}: decoded image did not match the original PNG bytes"


def run_case(executable, source):
    assert source in ("file", "stdin"), "choose file or stdin"
    assert os.path.isabs(executable), f"{source}: executable must be an absolute path"
    png = tiny_png()
    with tempfile.TemporaryDirectory(prefix="term-llm-a39-", dir="/tmp") as temp, \
            HTTPServer(("127.0.0.1", 0), OllamaFixture) as server:
        root = Path(temp).resolve()
        env = {key: str(root / leaf) for key, leaf in {
            "HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
            "XDG_CACHE_HOME": "cache", "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "run",
            "TMPDIR": "tmp", "PWD": "work",
        }.items()}
        for directory in env.values():
            Path(directory).mkdir(mode=0o700)
        env.update(PATH="/usr/bin:/bin", TERM="dumb", LC_ALL="C.UTF-8",
                   TERM_LLM_SKIP_UPDATE_CHECK="1", GIT_CONFIG_NOSYSTEM="1",
                   NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
        proxy = f"http://127.0.0.1:{server.server_port}"
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[name] = env[name.lower()] = proxy
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        config.mkdir(mode=0o700)
        # Go treats `--tools none` as an unknown local tool; Blood defaults to
        # no local tools. Use the shared config instead of CLI-specific flags.
        (config / "config.yaml").write_text(
            "default_provider: ollama\ntools:\n  enabled: []\n"
            "providers:\n  ollama:\n    model: fixture\n"
            f"    base_url: http://127.0.0.1:{server.server_port}\n",
            encoding="utf-8",
        )
        argv = [executable, "ask", "--no-session", "--no-search", "--text",
                "--timeout", "3s", "-p", "ollama:fixture"]
        payload = png
        if source == "file":
            image = Path(env["PWD"]) / "literal-screenshot.png"
            image.write_bytes(png)
            argv.extend(("-f", str(image)))
            payload = b""
        argv.append(PROMPT)

        server.inferences = []
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            try:
                result = subprocess.run(argv, cwd=env["PWD"], env=env, input=payload,
                                        capture_output=True, timeout=10, check=False)
            except subprocess.TimeoutExpired:
                raise AssertionError(f"{source}: fixture ask timed out") from None
            except OSError:
                raise AssertionError(f"{source}: could not launch fixture executable") from None
        finally:
            server.shutdown()
            thread.join()

        count = len(server.inferences)
        assert count == 1, f"{source}: expected one inference, got {count} (ask exit {result.returncode})"
        endpoint, body = server.inferences[0]
        check_inference(source, endpoint, body, png)
        assert result.returncode == 0, f"{source}: ask exited with status {result.returncode}"
        assert REPLY.encode("ascii") in result.stdout, f"{source}: streamed fixture reply missing from stdout"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit("usage: test_images_journey.py /absolute/path/to/term-llm")
    for source in ("file", "stdin"):
        run_case(sys.argv[1], source)
