#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stdin_boundaries.py ./term-llm."""

import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


INLINE_MAX = 1024
HARD_MAX = 1536
QUESTION = "Synthetic stdin boundary question."
REPLY = "Synthetic boundary reply."
MARKER = "fixture-boundary:"


def payload(size):
    # Every case is valid UTF-8. Even the byte-overflow cases have fewer than
    # INLINE_MAX code points, so counting characters cannot pass this test.
    pairs, tail = divmod(size - len(MARKER), 2)
    return (MARKER + "é" * pairs + "x" * tail).encode("utf-8")


def check(binary):
    requests = []
    chunk = {"id": "fixture-1", "object": "chat.completion.chunk", "model": "fixture"}
    events = [
        dict(chunk, choices=[{"index": 0, "delta": {"role": "assistant", "content": REPLY},
                              "finish_reason": None}]),
        dict(chunk, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
    ]
    stream = ("".join(f"data: {json.dumps(event)}\n\n" for event in events)
              + "data: [DONE]\n\n").encode("utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_args):
            pass

        def do_GET(self):
            requests.append((self.path, None))
            self.send_error(404)

        def do_POST(self):
            requests.append((self.path, None))
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65_536:
                    self.send_error(400)
                    return
                body = json.loads(self.rfile.read(size))
                requests[-1] = self.path, body
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(stream)))
                self.end_headers()
                self.wfile.write(stream)
            except (OSError, ValueError):
                self.close_connection = True

    with tempfile.TemporaryDirectory(prefix="a38-boundaries-", dir="/tmp") as temp:
        root = Path(temp)
        dirs = {key: root / name for key, name in (
            ("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
            ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
            ("XDG_STATE_HOME", "state"), ("TMPDIR", "tmp"),
        )}
        for directory in dirs.values():
            directory.mkdir(mode=0o700)
        config = dirs["XDG_CONFIG_HOME"] / "term-llm"
        config.mkdir()
        env = {key: str(directory) for key, directory in dirs.items()}
        env.update(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", TERM="dumb",
                   NO_COLOR="1", TERM_LLM_SKIP_UPDATE_CHECK="1")

        with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
            (config / "config.yaml").write_text(
                "default_provider: fixture-local\n"
                "providers:\n  fixture-local:\n    type: openai_compatible\n"
                "    model: fixture\n    api_key: synthetic-boundary-key\n"
                f"    base_url: http://127.0.0.1:{server.server_port}/v1\n"
                f"ask:\n  stdin_inline_max_bytes: {INLINE_MAX}\n  stdin_max_bytes: {HARD_MAX}\n",
                encoding="utf-8",
            )
            command = [str(binary), "ask", "--no-session", "-p", "fixture-local:fixture",
                       "--text", "--tools", "none", QUESTION]
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for label, size, mode in (
                    ("small", 64, "inline"),
                    ("inline exact", INLINE_MAX, "inline"),
                    ("inline plus one", INLINE_MAX + 1, "staged"),
                    ("hard exact", HARD_MAX, "staged"),
                    ("hard plus one", HARD_MAX + 1, "refused"),
                ):
                    raw = payload(size)
                    assert len(raw) == size and len(raw.decode("utf-8")) < INLINE_MAX, label
                    start = len(requests)
                    if mode == "refused":
                        # Keep the writer open: reaching hard+1 must suffice,
                        # without waiting for EOF or buffering the rest of the pipe.
                        reader, writer = os.pipe()
                        with os.fdopen(reader, "rb") as pipe, os.fdopen(writer, "wb", buffering=0) as tail:
                            assert tail.write(raw) == size, "incomplete fixture input"
                            result = subprocess.run(command, cwd=root, env=env, stdin=pipe,
                                                    capture_output=True, timeout=10)
                    else:
                        result = subprocess.run(command, cwd=root, env=env, input=raw,
                                                capture_output=True, timeout=10)
                    seen = requests[start:]
                    if mode == "refused":
                        assert result.returncode != 0, f"{label}: expected hard refusal"
                        assert not seen, f"{label}: dispatched a provider request"
                        error = f"stdin exceeds ask.stdin_max_bytes limit of {HARD_MAX} bytes"
                        assert error.encode() in result.stderr, f"{label}: missing hard limit diagnostic"
                        assert MARKER.encode() not in result.stdout + result.stderr, f"{label}: leaked stdin"
                        continue

                    assert result.returncode == 0, f"{label}: ask failed"
                    assert result.stdout.strip() == REPLY.encode(), f"{label}: missing SSE reply"
                    assert len(seen) == 1, f"{label}: expected one provider request"
                    path, body = seen[0]
                    assert path == "/v1/chat/completions" and isinstance(body, dict), label
                    assert body.get("model") == "fixture", f"{label}: wrong fixture model"
                    users = [m.get("content") for m in body.get("messages", []) if m.get("role") == "user"]
                    assert len(users) == 1 and isinstance(users[0], str), f"{label}: expected one user message"
                    content = users[0]
                    if mode == "inline":
                        expected = f"<<<<< STDIN >>>>>\n{raw.decode('utf-8')}\n<<<<< END STDIN >>>>>\n\n{QUESTION}"
                        assert content == expected, f"{label}: stdin was not framed inline"
                    else:
                        notice = (f'[User uploaded file: "stdin.txt" (MIME type: "text/plain", '
                                  f'size: {size} bytes). Contents are not included in model context.')
                        assert content.startswith(notice), f"{label}: missing byte-counted upload notice"
                        assert content.endswith(f"\n\n{QUESTION}"), f"{label}: missing authored question"
                        assert MARKER not in json.dumps(body), f"{label}: leaked staged stdin"
                        assert "<<<<< STDIN >>>>>" not in content, f"{label}: unexpected inline frame"
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /path/to/term-llm")
    check(Path(sys.argv[1]).resolve())
    print("OK: ask stdin inline and hard limits are inclusive byte counts")
