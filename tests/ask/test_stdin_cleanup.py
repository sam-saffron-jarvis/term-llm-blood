#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stdin_cleanup.py ./term-llm."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
from threading import Event, Thread


KEY = "a38-fixture-only-key"
MARKER = b"a38-private-pipe-sentinel"
PIPE = (MARKER + b"\n").ljust(16384, b"x")
QUESTION = "Review the staged text."
NOTICE_PATH = re.compile(r'Saved local path: ("(?:[^"\\]|\\.)*")\. ')


def observe_stage(request, tmpdir):
    assert MARKER not in request, "oversized pipe reached the provider"
    body = json.loads(request)
    assert body["model"] == "fixture", "wrong fixture model"
    user, = (m["content"] for m in body["messages"] if m["role"] == "user")
    assert user.startswith('[User uploaded file: "stdin.txt"'), "missing upload notice"
    assert user.endswith("\n\n" + QUESTION), "authored question changed"
    match = NOTICE_PATH.search(user)
    assert match is not None, "missing staged path"
    staged = Path(json.loads(match[1]))
    observe_private_file(staged, tmpdir)


def observe_private_file(staged, tmpdir):
    relative = staged.relative_to(tmpdir)
    assert len(relative.parts) == 2 and relative.name == "stdin.txt", "unexpected stage layout"
    dirname = relative.parts[0]
    assert dirname != "..", "stage path escapes private temp root"

    # Open only the validated, synthetic child entries, without following links.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    parent_fd = os.open(tmpdir, directory_flags)
    try:
        dir_fd = os.open(dirname, directory_flags, dir_fd=parent_fd)
        try:
            directory = os.fstat(dir_fd)
            assert directory.st_uid == os.getuid() and stat.S_IMODE(directory.st_mode) == 0o700
            file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            with os.fdopen(os.open(relative.name, file_flags, dir_fd=dir_fd), "rb") as source:
                info = os.fstat(source.fileno())
                assert stat.S_ISREG(info.st_mode), "stage is not a regular file"
                assert info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600
                assert source.read(len(PIPE) + 1) == PIPE, "staged bytes changed"
        finally:
            os.close(dir_fd)
    finally:
        os.close(parent_fd)


class Fixture(HTTPServer):
    timeout = 0.1

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(2)
        return connection, address

    def handle_error(self, request, client_address):
        self.failed = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.server.requests += 1
        self.send_error(400)

    def do_POST(self):
        fixture = self.server
        fixture.requests += 1
        try:
            assert self.path == "/v1/chat/completions"
            count = int(self.headers["Content-Length"])
            assert 0 < count <= 65536
            request = self.rfile.read(count)
            assert len(request) == count
            observe_stage(request, fixture.tmpdir)
            fixture.observed += 1
        except (AssertionError, KeyError, OSError, TypeError, ValueError):
            fixture.failed = True
            self.send_error(400)
            return

        error = b'{"error":{"message":"fixture denied","type":"invalid_request_error"}}'
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(error)))
        self.end_headers()
        self.wfile.write(error)


def run_ask(binary, cwd, env):
    try:
        result = subprocess.run(
            [str(binary), "ask", "--no-session", "-p", "fixture-local:fixture",
             "--text", "--tools", "none", QUESTION],
            cwd=cwd, env=env, input=PIPE, capture_output=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        raise AssertionError("ask did not exit within the fixture timeout") from None
    assert result.returncode > 0, "expected an ordinary failed exit"
    assert not result.stdout, "failed ask emitted output"
    assert MARKER not in result.stderr and KEY.encode() not in result.stderr, "diagnostic leaked data"
    return result.stderr


class StalledMcp(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        fixture = self.server
        assert self.path == "/mcp"
        length = int(self.headers["Content-Length"])
        assert 0 < length <= 65536
        request = self.rfile.read(length)
        assert MARKER not in request and json.loads(request)["method"] == "initialize"
        directory, = fixture.tmpdir.iterdir()
        observe_private_file(directory / "stdin.txt", fixture.tmpdir)
        fixture.observed = True
        fixture.proc.send_signal(fixture.interrupt)
        # Never answer initialize. The CLI must exit before this is released.
        fixture.release.wait(timeout=15)


def check_setup_interrupt(binary, cwd, env, tmpdir, interrupt):
    with Fixture(("127.0.0.1", 0), StalledMcp) as fixture:
        fixture.tmpdir = tmpdir
        fixture.interrupt = interrupt
        fixture.release = Event()
        fixture.observed = fixture.failed = False
        mcp = json.dumps({"mcpServers": {"stall": {
            "type": "http", "url": f"http://127.0.0.1:{fixture.server_port}/mcp",
        }}})
        argv = [str(binary), "ask", "--no-session", "-p", "fixture-local:fixture",
                "--text", "--tools", "none", "--mcp", "stall", "--strict-mcp-config",
                "--mcp-config", mcp, QUESTION]
        with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            fixture.proc = proc
            thread = Thread(target=fixture.handle_request, daemon=True)
            # Allow startup before the request arrives; accepted sockets are bounded.
            fixture.timeout = 8
            thread.start()
            try:
                try:
                    stdout, stderr = proc.communicate(input=PIPE, timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise AssertionError("ask did not cancel stalled MCP initialization") from None
                assert fixture.observed and not fixture.failed, "MCP did not observe the complete stage"
                assert proc.returncode == 130, "setup interruption did not return through the CLI"
                assert not stdout and MARKER not in stderr and KEY.encode() not in stderr
                assert not any(tmpdir.iterdir()), "MCP setup interruption orphaned staged input"
            finally:
                fixture.release.set()
                thread.join(timeout=10)
                assert not thread.is_alive(), "MCP fixture did not shut down"


def check(binary, root):
    env = {
        "PATH": "/usr/bin:/bin", "TERM": "dumb", "NO_COLOR": "1", "LC_ALL": "C.UTF-8",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }
    dirs = {
        "HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache",
        "XDG_DATA_HOME": "data", "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "runtime",
        "TMPDIR": "tmp",
    }
    for key, name in dirs.items():
        path = root / name
        path.mkdir(mode=0o700)
        env[key] = str(path)
    config = root / "config" / "term-llm"
    config.mkdir(mode=0o700)
    cwd = root / "work"
    cwd.mkdir(mode=0o700)
    unusable = root / "not-a-directory"
    unusable.write_bytes(b"private temp parent blocker")
    tmpdir = root / "tmp"
    alias = root / "temp-alias"
    alias.symlink_to(tmpdir, target_is_directory=True)

    stop = Event()
    with Fixture(("127.0.0.1", 0), Handler) as fixture:
        fixture.tmpdir = tmpdir
        fixture.requests = fixture.observed = 0
        fixture.failed = False
        config_path = config / "config.yaml"
        config_path.write_text(
            "default_provider: fixture-local\n"
            "providers:\n  fixture-local:\n    type: openai_compatible\n"
            f"    base_url: 'http://127.0.0.1:{fixture.server_port}/v1'\n"
            f"    model: fixture\n    api_key: '{KEY}'\n"
            "ask:\n  stdin_inline_max_bytes: 4096\n  stdin_max_bytes: 32768\n",
            encoding="utf-8",
        )
        config_path.chmod(0o600)

        def serve():
            while not stop.is_set():
                fixture.handle_request()

        thread = Thread(target=serve, daemon=True)
        thread.start()
        try:
            stderr = run_ask(binary, cwd, {**env, "TMPDIR": str(unusable)})
            assert b"stage stdin file" in stderr.lower(), "unusable TMPDIR did not cause a staging error"
            assert fixture.requests == 0, "unusable TMPDIR reached the provider"
            assert unusable.read_bytes() == b"private temp parent blocker", "caller path changed"
            assert not any(tmpdir.iterdir()), "unusable TMPDIR left staging residue"

            stderr = run_ask(binary, cwd, {**env, "TMPDIR": str(alias)})
            assert b"stage stdin file" in stderr.lower(), "symlink TMPDIR was not refused"
            assert fixture.requests == 0, "symlink TMPDIR reached the provider"
            assert alias.is_symlink() and not any(tmpdir.iterdir()), "symlink or target was changed"

            stderr = run_ask(binary, cwd, env)
            assert b"401" in stderr, "provider failure was not reported"
            assert not any(tmpdir.iterdir()), "provider failure orphaned staged input"

            for interrupt in (signal.SIGINT, signal.SIGTERM):
                check_setup_interrupt(binary, cwd, env, tmpdir, interrupt)
                assert fixture.requests == 1, "interrupted setup contacted the provider"
        finally:
            stop.set()
            thread.join(timeout=4)
            assert not thread.is_alive(), "fixture did not shut down"
        assert not fixture.failed, "fixture failed while checking private staged input"
        assert fixture.requests == fixture.observed == 1, "expected one observed stage before provider failure"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 -B tests/ask/test_stdin_cleanup.py /path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="blood-a38-cleanup-", dir="/tmp") as temp:
        check(Path(sys.argv[1]).resolve(), Path(temp).resolve())
    print("OK: unsafe TMPDIR prevented dispatch; provider failure and MCP setup signals cleaned the stage")
