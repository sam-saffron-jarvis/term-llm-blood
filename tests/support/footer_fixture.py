"""Real executable, decoded terminal cells, gated loopback streaming."""

import http.server, sys, os, time, threading, json, tempfile
from pathlib import Path
from types import SimpleNamespace
from chat_session_fixture import Terminal, Screen


class Cells(Screen):
    visible = True

    def control(self, params, op):
        if params == "?25" and op in "hl":
            self.visible = op == "h"
        super().control(params, op)


class Footer:
    def __init__(self, cols=80, rows=16, args=(), model="qwen3.5:9b", color=True, *, search=False):
        self.requests = []
        self.first = threading.Event()
        self.last = threading.Event()
        self.args = args
        self.rows = rows
        self.cols = cols
        self.model = model
        self.color = color
        self.search = search

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        home = Path(self.tmp.name)
        cfg = home / ".config/term-llm"
        cfg.mkdir(parents=True)
        owner = self

        class Peer(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.requests.append(data)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    if not owner.first.wait(12):
                        return
                    self.wfile.write(
                        b'data: {"choices":[{"index":0,"delta":{"content":"Pears are ripe."}}]}\n\n'
                    )
                    self.wfile.flush()
                    if not owner.last.wait(12):
                        return
                    self.wfile.write(
                        b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":321,"completion_tokens":5,"total_tokens":326}}\n\ndata: [DONE]\n\n'
                    )
                    self.wfile.flush()
                except OSError:
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        (cfg / "config.yaml").write_text(
            f"default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n    model: {self.model}\n    base_url: http://127.0.0.1:{self.server.server_port}/v1\n    api_key: fixture\n"
        )
        env = dict(
            PATH="/usr/bin:/bin",
            TERM="xterm-256color",
            COLORTERM="truecolor",
            LC_ALL="C.UTF-8",
            SHELL="/bin/sh",
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / ".config"),
            TERM_LLM_SKIP_UPDATE_CHECK="1",
        )
        if not self.color:
            env["NO_COLOR"] = "1"
        exe = str(Path(sys.argv[1]).resolve())
        # Isolate footer mechanics from Go's default web-search badge. Search
        # tests can opt in explicitly or pass None to exercise the CLI default.
        search = {False: ['--no-search'], True: ['--search'], None: []}[self.search]
        self.t = Terminal(
            exe, [exe, "chat", "--approval", "prompt", *search, *self.args], env, home, self.rows, self.cols
        )
        self.t.frame = Cells(self.rows, self.cols)
        threading.Thread(
            target=self.server.serve_forever, args=(0.02,), daemon=True
        ).start()
        try:
            self.wait(lambda v: v.status and "❯" in v.lines[-3])
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *a):
        self.first.set()
        self.last.set()
        self.t.close()
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def release(self):
        self.first.set()

    def finish(self):
        self.first.set()
        self.last.set()

    def send(self, s):
        self.t.send(s.encode() if isinstance(s, str) else s)

    def resize(self, cols, rows=16):
        self.t.resize(rows, cols)

    def wait(self, pred, timeout=4):
        end = time.monotonic() + timeout
        while True:
            lines = self.t.screen().split("\n")
            s = self.t.frame
            v = SimpleNamespace(
                lines=lines, status=lines[-1], x=s.x, y=s.y, visible=s.visible
            )
            if pred(v) and not self.t.read(0.012):
                return v
            if self.t.eof or time.monotonic() > end:
                raise AssertionError((v.x, v.y, v.visible, lines[-8:]))
            self.t.read(0.02)
