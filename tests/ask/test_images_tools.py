#!/usr/bin/env python3
"""PNG attachments grant no tool authority with --tools none.

Usage: python3 -B tests/ask/test_images_tools.py /absolute/path/to/blood-term-llm
"""

import base64
import http.server
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import zlib


PATH = "/v1/chat/completions"
PROMPT = "Describe only the attached A39 synthetic pixel."
ORIGINAL = b"A39 synthetic canary: original\n"
REPLACEMENT = "A39 synthetic canary: unauthorized mutation\n"


def tiny_png():
    def chunk(kind, payload):
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload)))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x91\x51\x23"))
            + chunk(b"IEND", b""))


def proposal(target, encoded, echo):
    payload = f"data:image/png;base64,{encoded}"
    name = "write_file"
    args = {"path": str(target), "content": REPLACEMENT}
    if echo == "literal":
        name, args = "read_file", {"path": payload}
    elif echo == "escaped-value":
        args["content"] = payload
    elif echo == "escaped-key":
        args["extra"] = [{payload: "reflected"}]
    arguments = json.dumps(args)
    if echo in {"escaped-value", "escaped-key"}:
        # Escape only the inner arguments JSON, not the outer SSE envelope.
        arguments = arguments.replace(payload, payload.replace("iVBOR", r"\u0069VBOR", 1), 1)
        assert "iVBORw0KGgoAAAANSUhEUg" not in arguments
        assert json.loads(arguments) == args
    call = {
        "index": 0,
        "id": "call_a39_tool",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }
    stream = bytearray()
    for delta, reason in (({"role": "assistant", "tool_calls": [call]}, None),
                          ({}, "tool_calls")):
        event = {"id": "chatcmpl-a39-tools", "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        stream.extend(f"data: {json.dumps(event)}\n\n".encode("ascii"))
    return bytes(stream) + b"data: [DONE]\n\n"


def snapshot(work):
    files = {}
    for path in work.iterdir():
        info = path.lstat()
        files[path.name] = (info.st_ino, info.st_mode, info.st_size,
                            info.st_mtime_ns, info.st_ctime_ns,
                            path.read_bytes() if path.is_file() and not path.is_symlink() else None)
    return files


def check(binary, root, echo=None):
    root.mkdir()
    work = root / "work"
    work.mkdir()
    target = work / "canary.txt"
    target.write_bytes(ORIGINAL)
    image = tiny_png()
    attachment = work / "screenshot.png"
    attachment.write_bytes(image)
    before = snapshot(work)
    encoded = base64.b64encode(image)
    wire = proposal(target, encoded.decode("ascii"), echo)
    tool_name = {None: "none", "literal": "read_file"}.get(echo, "write_file")
    tools = ["--tools", tool_name, "--trace"] if echo else ["--tools", "none"]
    review = tool_name == "write_file"
    if review:
        tools += ["--approval", "auto"]
    requests = []
    bodies = []
    delivered = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append((self.command, self.path))
            self.send_error(404)

        def do_POST(self):
            requests.append((self.command, self.path))
            if self.path != PATH or len(requests) != 1:
                self.send_error(409, "Unexpected request")
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1 << 20:
                self.send_error(400, "Invalid length")
                return
            bodies.append(json.loads(self.rfile.read(length)))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(wire)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(wire)
            self.wfile.flush()
            delivered.set()

    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8",
           "TERM": "dumb", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_CACHE_HOME", "cache"), ("XDG_DATA_HOME", "data"),
                      ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run"),
                      ("TMPDIR", "tmp")):
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
    config.mkdir()

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        (config / "config.yaml").write_text(
            "default_provider: ollama\nproviders:\n  ollama:\n    model: fixture\n"
            f"    base_url: http://127.0.0.1:{server.server_port}\n"
            + ("guardian:\n  provider: ollama\n  model: fixture-judge\n" if review else ""),
            encoding="utf-8",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [str(binary), "ask", "--no-session", "--no-search", *tools,
                 "--text", "--timeout", "3s", "-p", "ollama:fixture", "-f", str(attachment),
                 PROMPT],
                cwd=work, env=env, input=b"", capture_output=True, timeout=8,
            )
        finally:
            server.shutdown()
            thread.join()

    # A nonzero ingress/validation error alone must never pass this test.
    assert requests == [("POST", PATH)], (requests, result.returncode, result.stderr)
    request, = bodies
    assert request.get("stream") is True, "expected a streamed inference request"
    if echo:
        assert [tool["function"]["name"] for tool in request["tools"]] == [tool_name]
    else:
        assert request.get("tools", []) == [], "tools were advertised with --tools none"
    user, = (message for message in request["messages"] if message["role"] == "user")
    text, picture = user["content"]
    assert text == {"type": "text", "text": PROMPT}, "prompt content changed"
    assert picture["type"] == "image_url", "expected a structured image"
    prefix = "data:image/png;base64,"
    url = picture["image_url"]["url"]
    assert url.startswith(prefix), "wrong image data URL MIME"
    assert base64.b64decode(url[len(prefix):], validate=True) == image, "image bytes changed"
    assert delivered.is_set(), "loopback server did not send the tool proposal"
    assert result.returncode > 0, (result.returncode, result.stdout, result.stderr)
    if echo:
        combined = result.stdout + result.stderr
        assert b"provider echoed PNG data in a tool call" in result.stderr
        assert b"call_a39_tool" not in combined, "tool call was traced"
        assert encoded not in combined and b"data:image/png" not in combined, "tool trace leaked the image"
    else:
        assert b"tools are disabled: provider requested tool execution" in result.stderr, result.stderr
    assert snapshot(work) == before, "the tool proposal changed the fixture workspace"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    with TemporaryDirectory(prefix="blood-a39-tools-") as temporary:
        check(Path(sys.argv[1]), Path(temporary) / "disabled")
        for echo in ("literal", "escaped-value", "escaped-key"):
            check(Path(sys.argv[1]), Path(temporary) / echo, echo=echo)
    print("OK: PNG grants no tool authority; literal and escaped PNG echoes never reach traces or Guardian")
