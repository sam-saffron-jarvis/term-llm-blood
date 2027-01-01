"""The file-gated loop retains only the previous output with --history 1."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


MODEL = "fixture"
SYSTEM = "Synthetic history fixture instructions."
PROMPT = "Inspect {{state.txt}}."
STATES = ("state-one", "state-two", "state-three")
# Exactly 500 UTF-8 bytes, with the final code point ending at the boundary.
FIRST_PREFIX = "reply-one:" + "x" * (498 - len("reply-one:")) + "é"
FIRST_TAIL = "unretained-reply-one-tail"
REPLIES = (f" \t{FIRST_PREFIX}{FIRST_TAIL}\t ", "reply-two", "reply-three")


class OllamaFixture(BaseHTTPRequestHandler):
    timeout = 4

    def log_message(self, *_):
        pass

    def send_body(self, content_type, body):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def unexpected(self):
        self.server.unexpected.append((self.command, self.path))
        self.send_error(404)

    def do_GET(self):
        if self.path == "/api/tags":
            self.send_body("application/json", json.dumps({"models": [{"name": MODEL, "model": MODEL}]}))
        else:
            self.unexpected()

    def do_POST(self):
        size = int(self.headers['Content-Length'])
        assert 0 < size <= 32 * 1024, size
        request = json.loads(self.rfile.read(size))
        if self.path == "/api/show":
            self.send_body("application/json", json.dumps({"capabilities": ["completion"],
                                                           "model_info": {"fixture.context_length": 8192}}))
            return
        if self.path not in ("/api/chat", "/v1/chat/completions"):
            self.unexpected()
            return

        index = len(self.server.inferences)
        self.server.inferences.append(request)
        if index >= len(REPLIES):
            self.unexpected()
            return
        # Publish state before releasing the reply; the next turn needs no sleeps.
        if index + 1 < len(STATES):
            (self.server.root / "state.txt").write_text(STATES[index + 1], encoding="utf-8")
        else:
            (self.server.root / "done.txt").write_text("COMPLETE\n", encoding="utf-8")

        reply = REPLIES[index]
        if self.path == "/api/chat":
            message = {"model": MODEL, "done": True, "done_reason": "stop",
                       "message": {"role": "assistant", "content": reply},
                       "prompt_eval_count": 120, "eval_count": 30}
            self.send_body("application/x-ndjson", json.dumps(message) + "\n")
        else:
            envelope = {"id": "history-fixture", "object": "chat.completion.chunk", "model": MODEL}
            chunks = [
                dict(envelope, choices=[{"index": 0, "finish_reason": None,
                                        "delta": {"role": "assistant", "content": reply}}]),
                dict(envelope, choices=[{"index": 0, "finish_reason": "stop", "delta": {}}]),
                dict(envelope, choices=[], usage={"prompt_tokens": 120, "completion_tokens": 30,
                                                  "total_tokens": 150}),
            ]
            sse = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            self.send_body("text/event-stream", sse)


def assert_history(inferences):
    assert len(inferences) == 3, f"expected three inferences and no summarizer, got {len(inferences)}"
    previous = (None, FIRST_PREFIX + "...", REPLIES[1])
    for index, (request, state, summary) in enumerate(zip(inferences, STATES, previous)):
        assert request["model"] == MODEL and request["stream"] is True, request
        assert not request.get("tools"), request
        messages = request["messages"]
        assert [message["role"] for message in messages] == ["system", "user"], messages
        assert messages[0]["content"] == SYSTEM, messages[0]
        content = messages[1]["content"]
        base = PROMPT.replace("{{state.txt}}", state)
        if summary is None:
            assert content == base, content
        else:
            heading = f"{base}\n\n## Previous Iterations\n\n### Iteration {index} ("
            suffix = f"s)\nOutput: {summary}\n\n"
            # Anchor the whole prompt but do not assume a particular elapsed second.
            assert re.fullmatch(re.escape(heading) + r"[0-9]+" + re.escape(suffix), content), content
    assert "reply-one:" not in inferences[2]["messages"][1]["content"], "oldest entry was not evicted"


def exercise(binary):
    with TemporaryDirectory(prefix="a48-history-") as directory, \
            ThreadingHTTPServer(("127.0.0.1", 0), OllamaFixture) as server:
        root = Path(directory)
        host = f"http://127.0.0.1:{server.server_port}"
        server.root = root
        server.inferences = []
        server.unexpected = []
        env = {"HOME": str(root), "PATH": "/usr/bin:/bin", "TERM": "dumb", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "OLLAMA_HOST": host,
               "HTTP_PROXY": host, "HTTPS_PROXY": host, "ALL_PROXY": host, "NO_PROXY": "127.0.0.1"}
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
                    "XDG_RUNTIME_DIR", "TMPDIR"):
            private = root / key.lower()
            private.mkdir(mode=0o700)
            env[key] = str(private)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.write_text(f"default_provider: ollama\nproviders:\n  ollama:\n    type: ollama\n"
                          f"    model: {MODEL}\n    base_url: {host}\ntools:\n  enabled: []\n", encoding="utf-8")
        (root / "state.txt").write_text(STATES[0], encoding="utf-8")
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = subprocess.run(
                [str(binary), "loop", "-p", f"ollama:{MODEL}", "-m", SYSTEM, "--no-session",
                 "--no-search", "--max", "4", "--history", "1", "--done-file", "done.txt:COMPLETE", PROMPT],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, encoding="utf-8", timeout=15,
            )
        finally:
            server.shutdown()
            worker.join()
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert not server.unexpected, server.unexpected
        assert "[loop] Done condition met after 3 iterations" in result.stderr, result.stderr
        assert "failed" not in result.stderr and "Max iterations" not in result.stderr, result.stderr
        positions = [result.stdout.find(token) for token in (FIRST_TAIL, *REPLIES[1:])]
        assert 0 <= positions[0] < positions[1] < positions[2], result.stdout
        assert_history(server.inferences)
    print("PASS loop --history 1 retains one bounded summary in three fresh turns")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    exercise(Path(sys.argv[1]))
