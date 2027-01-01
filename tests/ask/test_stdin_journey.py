"""A38 g03: run the same oversized stdin journey against one absolute executable."""

import base64
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading


MARKER = b"A38_PRIVATE_STDIN_MARKER"
ROW = MARKER + b" is a synthetic text row.\n"
PAYLOAD = (ROW * (16384 // len(ROW) + 1))[:16384]
REPLY = "A38StagedInputReceipt"
QUESTION = "q"
NOTICE = re.compile(
    r'\[User uploaded file: "stdin\.txt" \(MIME type: "text/plain", size: 16384 bytes\)\. '
    r'Contents are not included in model context\. Saved local path: "([^"\\\x00-\x1f]+)"\. '
    r'Use available file or shell tools to inspect it\.\]\n\n' + re.escape(QUESTION)
)


def observe_request(root, body):
    # Inspect the whole request, not just the user message where the notice belongs.
    assert MARKER not in body, "raw stdin reached the provider"
    assert base64.b64encode(PAYLOAD) not in body, "staged stdin was sent as base64"
    obj = json.loads(body)
    assert MARKER.decode("ascii") not in json.dumps(obj), "stdin was sent as escaped JSON"
    assert obj.get("model") == "fixture", "wrong fixture model"
    users = [message["content"] for message in obj["messages"] if message["role"] == "user"]
    assert len(users) == 1 and isinstance(users[0], str), "expected one text user message"
    match = NOTICE.fullmatch(users[0])
    assert match is not None, "missing Go stdin upload notice, declared size, or question"

    path = Path(match[1])
    assert path.is_absolute() and root in path.parents and ".." not in path.parts, (
        "stage path is outside the private fixture root"
    )
    # Traverse only fixture-owned directories; never follow a symlink supplied
    # by the request, even if an ancestor is replaced between checks.
    dirs = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent_fd = os.open(root, dirs)
    try:
        for component in path.relative_to(root).parts[:-1]:
            next_fd = os.open(component, dirs, dir_fd=parent_fd)
            os.close(parent_fd)
            parent_fd = next_fd
        parent = os.fstat(parent_fd)
        assert stat.S_IMODE(parent.st_mode) == 0o700 and parent.st_uid == os.getuid(), (
            "stage directory is not private"
        )
        fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)
    with os.fdopen(fd, "rb") as staged:
        info = os.fstat(staged.fileno())
        assert stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid(), "not an owned regular file"
        assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1, (
            "stage file is not private"
        )
        assert staged.read(len(PAYLOAD) + 1) == PAYLOAD, "live stage bytes do not match stdin"
    return path


def completion():
    chunk = {"id": "a38-fixture", "object": "chat.completion.chunk", "model": "fixture"}
    events = [
        dict(chunk, choices=[{"index": 0, "delta": {"role": "assistant", "content": REPLY},
                              "finish_reason": None}]),
        dict(chunk, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
    ]
    return ("".join(f"data: {json.dumps(event)}\n\n" for event in events)
            + "data: [DONE]\n\n").encode("ascii")


class Fixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def send(self, body, content_type):
        with suppress(BrokenPipeError, ConnectionResetError, TimeoutError):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            self.send(b'{"object":"list","data":[{"id":"fixture","object":"model"}]}',
                      "application/json")
        else:
            self.send_error(404)

    def do_POST(self):
        self.server.posts += 1
        # Finish on the expected endpoint even when the assertion fails, so old
        # Blood fails at the privacy observation rather than at provider setup.
        if self.path != "/v1/chat/completions":
            self.server.failure = "request did not reach Chat Completions"
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", ""))
            assert 0 < size <= 128 * 1024, "unexpected fixture body size"
            raw = self.rfile.read(size)
            assert len(raw) == size, "incomplete fixture request"
            self.server.staged_path = observe_request(self.server.root, raw)
        except AssertionError as exc:
            self.server.failure = str(exc)
        except (OSError, KeyError, ValueError, TypeError, AttributeError, RuntimeError):
            self.server.failure = "could not inspect fixture request or live stage file"
        self.send(completion(), "text/event-stream")


def journey(executable):
    with tempfile.TemporaryDirectory(prefix="term-llm-a38-", dir="/tmp") as temp, \
            HTTPServer(("127.0.0.1", 0), Fixture) as server:
        root = Path(temp).resolve()
        env = {key: str(root / leaf) for key, leaf in {
            "HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
            "XDG_CACHE_HOME": "cache", "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "run",
            "TMPDIR": "tmp", "PWD": "work",
        }.items()}
        for directory in env.values():
            Path(directory).mkdir(mode=0o700)
        env.update(PATH="/usr/bin:/bin", TERM="dumb", LC_ALL="C.UTF-8",
                   TERM_LLM_SKIP_UPDATE_CHECK="1", GIT_CONFIG_NOSYSTEM="1")
        config_dir = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        config_dir.mkdir(mode=0o700)
        (config_dir / "config.yaml").write_text(
            "default_provider: fixture-local\nprovider_discovery: config\nauto_compact: false\n"
            "tools:\n  enabled: []\nskills:\n  enabled: false\n"
            "ask:\n  stdin_inline_max_bytes: 4096\n  stdin_max_bytes: 32768\n"
            "providers:\n  fixture-local:\n    type: openai_compatible\n"
            "    model: fixture\n    api_key: synthetic-a38-key\n"
            f"    base_url: http://127.0.0.1:{server.server_port}/v1\n",
            encoding="utf-8",
        )
        # Go does not accept `--tools none`. The common config enables no default
        # tools; Go's own automatic upload tool selection is outside this journey.
        argv = [executable, "ask", "--no-session", "-p", "fixture-local:fixture", "--text", QUESTION]
        server.root, server.posts, server.failure, server.staged_path = root, 0, None, None
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            try:
                result = subprocess.run(argv, cwd=env["PWD"], env=env, input=PAYLOAD,
                                        capture_output=True, timeout=10, check=False)
            except subprocess.TimeoutExpired:
                raise AssertionError("fixture ask timed out") from None
            except OSError:
                raise AssertionError("could not launch fixture executable") from None
        finally:
            server.shutdown()
            thread.join()
        assert server.posts == 1, f"expected one inference, got {server.posts}"
        assert server.failure is None, server.failure
        assert result.returncode == 0, f"fixture ask exited with status {result.returncode}"
        assert REPLY.encode("ascii") in result.stdout, "fixture reply missing from stdout"
        assert server.staged_path is not None, "no live staged file observed"
        assert not os.path.lexists(server.staged_path), "stage file survived the ask process"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit("usage: test_stdin_journey.py /absolute/path/to/term-llm")
    journey(sys.argv[1])
