"""Loopback-only Responses and Messages providers for refusal tests."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from chatgpt_driver import sse_chunks


PROMPT = "Check the local refusal fixture."
WHY = "flagged for the local fixture"
NOTICE = b"\xe2\x9a\xa0 primary:fixture-model refused this request"


def events(*values):
    return 200, "text/event-stream", b"".join(sse_chunks(values))


def policy(code="cyber_policy", message=WHY, before=()):
    return events(*before, {"type": "response.failed", "response": {"error": {"code": code, "message": message}}})


def messages(reason, details=None, tool=False, complete=True, text=""):
    items = [{"type": "message_start", "message": {"usage": {"input_tokens": 5}}}]
    if text:
        items += [
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
            {"type": "content_block_stop", "index": 0},
        ]
    if tool:
        items += [
            {"type": "content_block_start", "index": 0, "content_block": {
                "type": "tool_use", "id": "fixture-call", "name": "read_file", "input": {"path": "sample.txt"}}},
            {"type": "content_block_stop", "index": 0},
        ]
    items.append({"type": "message_delta", "delta": {"stop_reason": reason, "stop_details": details}})
    if complete:
        items.append({"type": "message_stop"})
    return events(*items)


def answer(text="handled by the target"):
    return events(
        {"type": "response.output_text.delta", "delta": text},
        {"type": "response.completed", "response": {"status": "completed", "output": [],
                                                    "usage": {"input_tokens": 19, "output_tokens": 7}}})


def compatible_answer(text):
    first = {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
    last = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    return 200, "text/event-stream", (f"data: {json.dumps(first)}\n\ndata: {json.dumps(last)}\n\ndata: [DONE]\n\n".encode())


def call(path):
    item = {"type": "function_call", "call_id": "call-1", "id": "item-1", "name": "read_file",
            "arguments": json.dumps({"path": path})}
    return events({"type": "response.output_item.done", "output_index": 0, "item": item},
                  {"type": "response.completed", "response": {"status": "completed", "output": [item]}})


class Lab:
    """Two fake providers, and every request each of them received."""

    def __enter__(self):
        lab = self
        self.requests, self.source, self.target = [], [], []

        class Fixture(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                side = self.path.split("/")[1]
                lab.requests.append((side, body))
                queue = lab.source if side == "source" else lab.target
                plan = queue.pop(0) if queue else (500, "application/json", b"{}")
                if callable(plan):
                    plan = plan(body)
                status, kind, reply = plan
                if isinstance(reply, tuple):
                    first, release, last = reply
                else:
                    first, release, last = reply, None, b''
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(first) + len(last)))
                self.end_headers()
                try:
                    self.wfile.write(first)
                    self.wfile.flush()
                    if release is not None and release.wait(8):
                        self.wfile.write(last)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # a test may cancel while a partial reply is streaming

        self.temp = tempfile.TemporaryDirectory(prefix="provider-refusal-")
        self.root = Path(self.temp.name).resolve()
        (self.root / "sample.txt").write_text("synthetic fixture", encoding="utf-8")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp.cleanup()

    def configure(self, source, rule="", *, kind="openai", target=(), target_kind="openai", backup="", key="fake-backup-key", top=""):
        self.requests.clear()
        self.source, self.target = list(source), list(target)
        port = self.server.server_port
        config = self.root / "config.yaml"
        config.write_text(f"""default_provider: primary
{top}providers:
  primary:
    type: {kind}
    model: fixture-model
    base_url: http://127.0.0.1:{port}/source/v1
    api_key: fake-primary-key
{rule}  backup:
    type: {target_kind}
    model: backup-model
    base_url: http://127.0.0.1:{port}/target/v1
    api_key: {key}
{backup}""", encoding="utf-8")
        config.chmod(0o600)
        self.config = config
        return config

    @property
    def sides(self):
        return [side for side, _ in self.requests]

    def run(self, *args, cwd=None, env=None):
        return subprocess.run(
            [str(Path(sys.argv[1]).resolve()), "--config", str(self.config), *args],
            cwd=self.root if cwd is None else cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
            env={"HOME": str(self.root), "XDG_CONFIG_HOME": str(self.root), "XDG_DATA_HOME": str(self.root),
                 "TERM": "dumb", "PATH": "/usr/bin:/bin", **(env or {})})

    def ask(self, source, rule="", *args, flags=("--text", "--no-session"), **options):
        self.configure(source, rule, **options)
        return self.run("ask", "--no-spinner", *flags, *args, PROMPT)
