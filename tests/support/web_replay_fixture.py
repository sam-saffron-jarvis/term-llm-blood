"""Private, gated loopback provider and real Blood listener for A50 tests."""

import http.client
import json
from pathlib import Path
from queue import Empty, Full, Queue
import select
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


_HOST = "127.0.0.1"
_TIMEOUT = 8
_UPSTREAM_PATH = "/v1/chat/completions"


def _frame(delta, finish=None):
    event = {
        "id": "chatcmpl-a50-fixture",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "tiny",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")


class _Turn:
    """Release upstream frames in order; no response bytes before release."""

    def __init__(self, body):
        self.body = body
        self.peer_closed = threading.Event()
        self._ended = threading.Event()
        self._commands = Queue(maxsize=256)
        self._submitted_terminal = False

    def _submit(self, kind, payload=b""):
        if self._submitted_terminal or self._ended.is_set():
            raise AssertionError("upstream turn is no longer accepting frames")
        try:
            self._commands.put((kind, payload), timeout=_TIMEOUT)
        except Full as exc:
            raise AssertionError("upstream fixture frame queue remained full") from exc
        self._submitted_terminal = kind != "text"

    def send(self, text):
        """Release one text delta without finishing the upstream response."""
        self._submit("text", _frame({"content": text}))

    def finish(self):
        """Release a valid stop and EOF after any queued deltas."""
        self._submit("finish", _frame({}, "stop") + b"data: [DONE]\n\n")

    def fail(self):
        """Drop the upstream transport without a successful stop or terminator."""
        self._submit("fail")

    def _stream(self, handler, stopping):
        conn = handler.connection
        started = False
        try:
            while not stopping.is_set():
                # Observe reader EOF/reset independently of releasing a tail;
                # fixture-initiated finish/fail never sets peer_closed.
                readable, _, _ = select.select([conn], [], [], 0)
                if readable and not conn.recv(1, socket.MSG_PEEK):
                    self.peer_closed.set()
                    return
                try:
                    kind, payload = self._commands.get(timeout=0.025)
                except Empty:
                    continue
                if kind == "fail":
                    return
                if not started:
                    handler.send_response(200)
                    handler.send_header("Content-Type", "text/event-stream")
                    handler.send_header("Transfer-Encoding", "chunked")
                    handler.send_header("Connection", "close")
                    handler.end_headers()
                    started = True
                chunk = f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n"
                if kind == "finish":
                    chunk += b"0\r\n\r\n"
                handler.wfile.write(chunk)
                handler.wfile.flush()
                if kind == "finish":
                    return
        except ConnectionError:
            self.peer_closed.set()
        finally:
            self._ended.set()


class Scenario:
    """Start an isolated ``serve web`` subprocess and synthetic model provider.

    ``posts`` contains decoded upstream request bodies, in the same order as
    ``next_request()``. HTTP connections and responses belong to the caller.
    """

    def __init__(self, exe, *, token="", base="/rejoin", persist=True):
        self.exe = Path(exe).resolve()
        self.token = token
        self.base = base.rstrip("/")
        self.persist = persist
        self.posts = []
        self.port = None
        self.root = None
        self.home = None
        self.process = None
        self._turns = Queue()
        self._stopping = threading.Event()
        self._temp = None
        self._upstream = None
        self._thread = None

    def __enter__(self):
        try:
            self._temp = tempfile.TemporaryDirectory(prefix="blood-a50-")
            self.root = Path(self._temp.name)
            # Deliberately do not inherit tokens, proxies, or app settings.
            self._env = {"PATH": "/usr/bin:/bin", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
            for key, leaf in (
                ("HOME", "home"), ("TMPDIR", "tmp"), ("XDG_CONFIG_HOME", "config"),
                ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "runtime"),
            ):
                directory = self.root / leaf
                directory.mkdir(mode=0o700)
                self._env[key] = str(directory)
            self.home = self.root / "home"
            self._start_upstream()
            config_dir = self.root / "config" / "term-llm"
            config_dir.mkdir(mode=0o700)
            (config_dir / "config.yaml").write_text(
                "default_provider: ollama\n"
                "providers:\n"
                "  ollama:\n"
                "    type: openai_compatible\n"
                "    model: tiny\n"
                f"    base_url: http://{_HOST}:{self._upstream.server_port}/v1\n"
                "    api_key: a50-fixture-only\n"
                "sessions:\n"
                f"  enabled: {str(self.persist).lower()}\n"
                "serve:\n"
                "  projects:\n"
                "    enabled: false\n",
                encoding="utf-8",
            )
            self._start()
            return self
        except BaseException:
            self.__exit__()
            raise

    def _start_upstream(self):
        scenario = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = _TIMEOUT

            def log_message(self, *_args):
                pass

            def do_POST(self):
                self.close_connection = True
                if self.path != _UPSTREAM_PATH:
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers.get("Content-Length", ""))
                    if not 0 < length <= 1024 * 1024:
                        raise ValueError("bad length")
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError("truncated request")
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        raise ValueError("expected object")
                except ValueError:
                    self.send_error(400)
                    return
                turn = _Turn(body)
                with recorded:
                    scenario.posts.append(body)
                    scenario._turns.put_nowait(turn)
                turn._stream(self, scenario._stopping)

        recorded = threading.Lock()
        self._upstream = ThreadingHTTPServer((_HOST, 0), Handler)
        # At teardown join handler threads as well as the accepting thread;
        # each read/write is bounded and the gate observes _stopping.
        self._upstream.daemon_threads = False
        thread = threading.Thread(
            target=self._upstream.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
        )
        thread.start()
        self._thread = thread

    def _start(self):
        with socket.socket() as listener:
            listener.bind((_HOST, 0))
            self.port = listener.getsockname()[1]
        auth = ["--auth", "bearer", "--token", self.token] if self.token else ["--no-auth"]
        self.process = subprocess.Popen(
            [self.exe, "serve", "web", "--port", str(self.port),
             "--base-path", self.base or "/", *auth],
            cwd=self.home, env=self._env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            code = self.process.poll()
            if code is not None:
                raise AssertionError(f"Blood serve exited before readiness (status {code})")
            try:
                with socket.create_connection((_HOST, self.port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.02)  # Startup probe only; provider timing uses the turn gates.
        raise AssertionError("Blood serve did not start listening within five seconds")

    def _stop(self):
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        self.process = None

    def restart(self):
        """Create a new CLI process using the same private home and XDG dirs."""
        self._stop()
        self._start()
        return self

    def __exit__(self, *_args):
        try:
            self._stop()
        finally:
            self._stopping.set()
            try:
                if self._upstream is not None:
                    if self._thread is not None:
                        self._upstream.shutdown()
                        self._thread.join(timeout=2)
                    self._upstream.server_close()
            finally:
                if self._temp is not None:
                    self._temp.cleanup()

    def request(self, method, path, body=None, headers=None, *, mounted=True):
        """Return the connection and unread response; never supply auth implicitly."""
        headers = dict(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
            if not any(name.lower() == "content-type" for name in headers):
                headers["Content-Type"] = "application/json"
        elif isinstance(body, str):
            body = body.encode("utf-8")
        connection = http.client.HTTPConnection(_HOST, self.port, timeout=_TIMEOUT)
        try:
            connection.request(method, self.base + path if mounted else path, body, headers)
            return connection, connection.getresponse()
        except BaseException:
            connection.close()
            raise

    def next_request(self, timeout=_TIMEOUT):
        """Wait for one actual upstream POST and return its release gate."""
        try:
            return self._turns.get(timeout=timeout)
        except Empty as exc:
            raise AssertionError("no upstream POST arrived before the fixture timeout") from exc
