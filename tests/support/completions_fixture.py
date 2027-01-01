"""Private loopback fixture for Blood-only Chat Completions tests; importing starts nothing."""

import http.client
import json
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


_DEFAULT_PROVIDER = """\
default_provider: ollama
providers:
  ollama:
    type: openai_compatible
    model: tiny
    base_url: http://127.0.0.1:{port}/v1
"""
_UPSTREAM_PATH = "/v1/chat/completions"


def _frame(delta, finish=None):
    body = {
        "id": "upstream-fixture",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "tiny",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(body) + "\n\n").encode("utf-8")


def _respond(handler, _body):
    payload = (
        _frame({"role": "assistant", "content": "hello "})
        + _frame({"content": "world"})
        + _frame({}, "stop")
        + b"data: [DONE]\n\n"
    )
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


class Scenario:
    """Run one Blood listener and one upstream fixture in a disposable environment.

    Paths passed to request/open are literal, including any mount prefix.
    An open response and its connection belong to the caller.
    """

    def __init__(self, exe, *, modes=("api",), base="/audit", flags=(),
                 provider_yaml=None, respond=None):
        self.exe = Path(exe).resolve()
        self.modes = tuple(modes)
        self.base = base
        self.flags = tuple(flags)
        self.provider_yaml = _DEFAULT_PROVIDER if provider_yaml is None else provider_yaml
        self.respond = _respond if respond is None else respond
        self.posts = []
        self.port = None
        self.root = None
        self.process = None
        self._temp = None
        self._server = None
        self._thread = None

    def __enter__(self):
        try:
            self._temp = tempfile.TemporaryDirectory(prefix="blood-")
            self.root = Path(self._temp.name)
            env = {"PATH": "/usr/bin:/bin", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
            for var, leaf in {
                "HOME": "home",
                "TMPDIR": "tmp",
                "XDG_CONFIG_HOME": "config",
                "XDG_DATA_HOME": "data",
                "XDG_STATE_HOME": "state",
                "XDG_CACHE_HOME": "cache",
                "XDG_RUNTIME_DIR": "runtime",
            }.items():
                directory = self.root / leaf
                directory.mkdir(mode=0o700)
                env[var] = str(directory)
            cwd = self.root / "cwd"
            cwd.mkdir(mode=0o700)
            self._start_upstream()
            config = self.root / "config.yaml"
            config.write_text(
                self.provider_yaml.replace("{port}", str(self._server.server_port)),
                encoding="utf-8",
            )
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                self.port = listener.getsockname()[1]
            argv = [
                self.exe, "--config", config, "serve", *self.modes,
                "--base-path", self.base or "/", "--port", str(self.port),
            ]
            auth_flags = {"--auth", "--token", "--no-auth"}
            if not any(flag.split("=", 1)[0] in auth_flags for flag in self.flags):
                argv.append("--no-auth")
            self.process = subprocess.Popen(
                [*argv, *self.flags], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            self._wait_ready()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _start_upstream(self):
        scenario = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 12

            def log_message(self, *_args):
                pass

            def do_POST(self):
                if self.path != _UPSTREAM_PATH:
                    self.send_error(404)
                    return
                try:
                    size = int(self.headers["Content-Length"] or "")
                    if not 0 < size <= 1024 * 1024:
                        raise ValueError("invalid fixture body size")
                    raw = self.rfile.read(size)
                    if len(raw) != size:
                        raise ValueError("truncated fixture body")
                    body = json.loads(raw)
                except ValueError:
                    self.send_error(400)
                    return
                scenario.posts.append(body)
                try:
                    scenario.respond(self, body)
                except (BrokenPipeError, ConnectionResetError):
                    # Cancellation tests intentionally close sockets mid-stream.
                    pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
        )
        thread.start()
        self._thread = thread

    def _wait_ready(self):
        # Probe the listener, not a specific route: boundary tests may intentionally
        # start a mode in which healthz is absent, or use bearer auth.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            code = self.process.poll()
            if code is not None:
                raise AssertionError(f"Blood serve exited before readiness (status {code})")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.02)
        raise AssertionError("Blood serve did not listen within five seconds")

    def __exit__(self, *_args):
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=2)
        finally:
            try:
                if self._server is not None:
                    if self._thread is not None:
                        self._server.shutdown()
                        self._thread.join(timeout=1)
                    self._server.server_close()
            finally:
                if self._temp is not None:
                    self._temp.cleanup()

    def open(self, method, path, body=None, headers=None):
        """Send a literal request and return the connection and unread response."""
        headers = dict(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
            if not any(name.lower() == "content-type" for name in headers):
                headers["Content-Type"] = "application/json"
        elif isinstance(body, str):
            body = body.encode("utf-8")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            connection.request(method, path, body, headers)
            return connection, connection.getresponse()
        except BaseException:
            connection.close()
            raise

    def request(self, method, path, body=None, headers=None):
        """Return (status, lowercase-header dict, raw bytes)."""
        connection, response = self.open(method, path, body, headers)
        try:
            with response:
                return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
        finally:
            connection.close()
