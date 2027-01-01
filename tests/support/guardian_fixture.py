"""Drive the real chat / ask CLIs with two independent synthetic SSE roles."""

import http.server, threading, tempfile, sys, time, json, subprocess, os
from pathlib import Path
from chat_driver import _turn_packets, _visible
from chat_session_fixture import Terminal

ALLOW = json.dumps(
    dict(
        outcome="allow",
        risk_level="low",
        user_authorization="high",
        rationale="User requested an isolated fixture change.",
    )
)
DENY = json.dumps(
    dict(
        outcome="deny",
        risk_level="high",
        user_authorization="unknown",
        rationale="Not authorized.",
    )
)
WRITE = ("write_file", {"path": "out.txt", "content": "plum"})
SHELL = ("shell", {"command": "printf x >> count.txt"})


class Guard:
    def __init__(
        self,
        calls=(WRITE,),
        verdicts=(ALLOW,),
        config="",
        fast="judge",
        model="primary",
        tools="write_file",
        cli=(),
        agent="",
        chat=False,
    ):
        self.main = []
        self.reviews = []
        self.calls = calls
        self.verdicts = verdicts
        self.model = model
        self.fast = fast
        self.config = config
        self.tools = tools
        self.cli = cli
        self.agent = agent
        self.release = threading.Event()
        self.exe = str(Path(sys.argv[1]).resolve())
        self.idle = ""

    def __enter__(self):
        owner = self

        class Peer(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"primary"},{"id":"judge"}]}')

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                review = data.get(
                    "model"
                ) != owner.model or ">>> APPROVAL REQUEST START" in str(
                    data["messages"]
                )
                if review:
                    i = len(owner.reviews)
                    owner.reviews.append(data)
                    reply = owner.verdicts[i] if i < len(owner.verdicts) else "HTTP500"
                    if reply == "HTTP500":
                        self.send_error(500)
                        return
                    if reply == "STALL":
                        owner.release.wait(3)
                        reply = ALLOW
                    packets = _turn_packets([ALLOW if reply == "TRUNCATED" else reply])
                    packets = packets[:1] if reply == "TRUNCATED" else packets
                else:
                    i = len(owner.main)
                    owner.main.append(data)
                    if i < len(owner.calls):
                        name, args = owner.calls[i]
                        packets = _turn_packets(
                            dict(calls=[(f"fixture-{i}", name, args)])
                        )
                    else:
                        packets = _turn_packets(["FINISHED"])
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for packet in packets:
                        self.wfile.write(packet)
                        self.wfile.flush()
                except OSError:
                    pass

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cfg = self.root / ".config/term-llm"
        cfg.mkdir(parents=True)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        self.port = self.srv.server_port
        self.file = cfg / "config.yaml"
        self.file.write_text(
            f"default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n    model: {self.model}\n    fast_model: {self.fast}\n    base_url: http://127.0.0.1:{self.port}/v1\n    api_key: fixture\n"
            + self.config
        )
        self.env = dict(
            PATH="/usr/bin:/bin",
            TERM="xterm-256color",
            COLORTERM="truecolor",
            HOME=str(self.root),
            XDG_CONFIG_HOME=str(cfg.parent),
            LC_ALL="C.UTF-8",
            SHELL="/bin/sh",
            TERM_LLM_SKIP_UPDATE_CHECK="1",
        )
        threading.Thread(
            target=self.srv.serve_forever, args=(0.02,), daemon=True
        ).start()
        return self

    def __exit__(self, *a):
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def args(self, mode):
        return [self.exe, mode, "--no-session", "--tools", self.tools, *self.cli] + (
            ["@" + self.agent] if self.agent else []
        )

    def run(self, prompt="Please write plum to out.txt"):
        return subprocess.run(
            self.args("ask") + ["--text", "--no-spinner", prompt],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
            timeout=13,
        )

    def start(self):
        return Terminal(self.exe, self.args("chat"), self.env, self.root, 26, 118)

    def chat(self, prompt="Please write plum to out.txt", answer=None):
        t = self.start()
        raw = []
        feed = t.frame.feed

        def log(data):
            raw.append(data)
            feed(data)

        t.frame.feed = log
        try:
            t.expect("Type a message")
            self.idle = t.screen().split("\n")[-1]
            t.send(prompt.encode() + b"\r")
            if answer is not None:
                t.expect("y/n")
                t.send(answer.encode())
            t.expect("FINISHED", timeout=8)
            t.expect_idle()
            t.send(b"/quit\r")
            t.finish()
            return _visible("".join(raw).encode())
        finally:
            t.close()
