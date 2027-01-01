"""Exercise a completion-driven loop against one absolute CLI executable."""

import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


MODEL = "fixture"
SYSTEM = "Answer with plain text."
PROMPT = "State on disk: {{state.txt}}"
STATES = ("A48InitialState", "A48UpdatedState")
REPLIES = ("A48FirstReply", "A48SecondReply")
NATIVE = "/api/chat"
COMPAT = "/v1/chat/completions"
MAXIMUM = 4


def json_bytes(obj):
    return json.dumps(obj).encode("ascii")


def stream_reply(endpoint, answer):
    if endpoint == NATIVE:
        first = {"model": MODEL, "message": {"role": "assistant", "content": answer},
                 "done": False}
        last = {"model": MODEL, "message": {"role": "assistant", "content": ""},
                "done": True, "done_reason": "stop", "prompt_eval_count": 12, "eval_count": 4}
        return "application/x-ndjson", json_bytes(first) + b"\n", json_bytes(last) + b"\n"

    header = {"id": "a48-fixture", "object": "chat.completion.chunk", "model": MODEL}
    first = dict(header, choices=[{"index": 0, "finish_reason": None,
                                   "delta": {"role": "assistant", "content": answer}}])
    last = dict(header, choices=[{"index": 0, "finish_reason": "stop", "delta": {}}])
    return ("text/event-stream", b"data: " + json_bytes(first) + b"\n\n",
            b"data: " + json_bytes(last) + b"\n\ndata: [DONE]\n\n")


class Fixture(http.server.BaseHTTPRequestHandler):
    timeout = 4

    def log_message(self, *_args):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        self.server.requests.append((self.command, self.path))
        return True

    def begin_reply(self, mime, length):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.end_headers()

    def reply_json(self, obj):
        body = json_bytes(obj)
        self.begin_reply("application/json", len(body))
        self.wfile.write(body)

    def do_CONNECT(self):
        # All proxy traffic must stay local, and CONNECT may not tunnel it away.
        self.send_error(403)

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
            if not 0 < size <= 32 * 1024:
                raise ValueError("invalid fixture request length")
            raw = self.rfile.read(size)
            body = json.loads(raw) if len(raw) == size else None
        except (OSError, ValueError):
            body = None
        if not isinstance(body, dict):
            self.send_error(400)
            return
        if self.path == "/api/show":
            self.reply_json({"capabilities": ["completion"], "model_info": {}, "details": {}})
            return

        index = len(self.server.inferences)
        self.server.inferences.append(body)
        if index >= len(REPLIES):
            self.send_error(400)
            return

        mime, first, last = stream_reply(self.path, REPLIES[index] + "\n")
        self.begin_reply(mime, len(first) + len(last))
        self.wfile.write(first)
        self.wfile.flush()
        # Each filesystem change is visible before the client can finish the turn.
        if index == 0:
            self.server.state_file.write_text(STATES[1], encoding="utf-8")
        else:
            self.server.done_file.write_text("COMPLETE\n", encoding="utf-8")
        self.wfile.write(last)


def assert_turn(body, expected_state):
    assert body.get("model") == MODEL, body
    assert body.get("stream") is True, body
    assert not body.get("tools"), body
    messages = body.get("messages")
    assert isinstance(messages, list), body
    assert all(isinstance(item, dict) for item in messages), messages
    assert [item.get("role") for item in messages] == ["system", "user"], messages
    assert messages[0].get("content") == SYSTEM, messages
    assert messages[1].get("content") == f"State on disk: {expected_state}", messages


def journey(executable):
    with tempfile.TemporaryDirectory(prefix="a48-journey-") as temp:
        root = Path(temp).resolve()
        dirs = {
            "HOME": root / "home",
            "XDG_CONFIG_HOME": root / "config",
            "XDG_CACHE_HOME": root / "cache",
            "XDG_DATA_HOME": root / "data",
            "XDG_RUNTIME_DIR": root / "runtime",
            "XDG_STATE_HOME": root / "state",
            "TMPDIR": root / "tmp",
            "PATH": root / "empty-bin",
        }
        for path in dirs.values():
            path.mkdir(mode=0o700)
        config = dirs["XDG_CONFIG_HOME"] / "term-llm"
        config.mkdir()
        work = root / "work"
        work.mkdir()

        with http.server.HTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.requests = []
            server.inferences = []
            server.state_file = work / "state.txt"
            server.done_file = work / "done.txt"
            server.state_file.write_text(STATES[0], encoding="utf-8")
            server.done_file.write_text("COMPLETE\n", encoding="utf-8")
            base = f"http://127.0.0.1:{server.server_port}"
            (config / "config.yaml").write_text(
                "default_provider: ollama\nprovider_discovery: config\n"
                "tools:\n  enabled: []\nskills:\n  enabled: false\n"
                f"providers:\n  ollama:\n    model: {MODEL}\n    base_url: {base}\n",
                encoding="utf-8",
            )
            env = {key: str(path) for key, path in dirs.items()}
            env.update(TERM_LLM_SKIP_UPDATE_CHECK="1", TERM="dumb", LC_ALL="C.UTF-8")
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env[key] = env[key.lower()] = base
            argv = [executable, "loop", "-p", f"ollama:{MODEL}", "--no-session",
                    "--no-search", "--max", str(MAXIMUM), "--done-file", "done.txt:COMPLETE",
                    "-m", SYSTEM, PROMPT]

            def run():
                return subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                      capture_output=True, timeout=20, check=False)

            worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            worker.start()
            try:
                early = run()
                assert early.returncode == 0, (early.returncode, early.stderr)
                assert b"[loop] Done condition met after 0 iterations" in early.stderr, early.stderr
                assert early.stdout == b"", early.stdout
                assert not server.requests, server.requests

                server.done_file.write_text("WAITING\n", encoding="utf-8")
                result = run()
                assert result.returncode == 0, (result.returncode, result.stderr)
                expected_stdout = [reply.encode("ascii") for reply in REPLIES]
                assert result.stdout.splitlines() == expected_stdout, result.stdout
                assert b"[loop] Done condition met after 2 iterations" in result.stderr, result.stderr
                assert b"[loop] Max iterations" not in result.stderr, result.stderr
                inference_routes = {("POST", NATIVE), ("POST", COMPAT)}
                allowed = inference_routes | {("POST", "/api/show"), ("GET", "/api/tags"),
                                              ("GET", "/v1/models")}
                assert set(server.requests) <= allowed, server.requests
                assert sum(hit in inference_routes for hit in server.requests) == 2, server.requests
                assert len(server.inferences) == 2, server.inferences
                for body, expected_state in zip(server.inferences, STATES):
                    assert_turn(body, expected_state)
            finally:
                server.shutdown()
                worker.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    journey(sys.argv[1])
