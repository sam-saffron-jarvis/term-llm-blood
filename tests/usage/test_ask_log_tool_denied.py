#!/usr/bin/env python3
"""Run with python3 -B tests/usage/test_ask_log_tool_denied.py /absolute/path/to/term-llm."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


PROMPT = "Answer without tools."
NOTE_NAME = "a43-private-tool-argument.txt"
NOTE_TEXT = "a43-private-tool-result"
CALL_ID = "call_a43_denied"
TOKENS = (19, 6)
CHAT_PATH = "/v1/chat/completions"


def completion():
    call = {
        "index": 0, "id": CALL_ID, "type": "function",
        "function": {"name": "read_file", "arguments": json.dumps({"path": NOTE_NAME})},
    }
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]},
                      "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": TOKENS[0], "completion_tokens": TOKENS[1]}},
    ]
    lines = ["data: " + json.dumps({"id": "fixture-turn", "object": "chat.completion.chunk",
                                    "model": "fixture", **chunk}) for chunk in chunks]
    return ("\n\n".join([*lines, "data: [DONE]", ""]) + "\n").encode()


class Fixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_args):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size < 65536:
            self.send_error(400)
            return
        request = json.loads(self.rfile.read(size))
        self.server.posts.append((self.path, request))
        if self.path != CHAT_PATH or len(self.server.posts) != 1:
            self.send_error(400)
            return
        body = completion()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def check(binary, root):
    env = {key: str(root / key) for key in (
        "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
        "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
    )}
    for path in env.values():
        Path(path).mkdir(mode=0o700)
    env.update(PATH="/usr/bin:/bin", TERM="dumb", LC_ALL="C.UTF-8",
               TERM_LLM_SKIP_UPDATE_CHECK="1", GIT_CONFIG_NOSYSTEM="1")
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
    config.mkdir(mode=0o700)
    (root / NOTE_NAME).write_text(NOTE_TEXT + "\n", encoding="utf-8")
    db = root / "sessions.db"
    with HTTPServer(("127.0.0.1", 0), Fixture) as server:
        (config / "config.yaml").write_text(
            "default_provider: fixture-local\nprovider_discovery: config\n"
            "skills:\n  enabled: false\nproviders:\n  fixture-local:\n"
            "    type: openai_compatible\n    model: fixture\n    api_key: synthetic-a43-key\n"
            f"    base_url: http://127.0.0.1:{server.server_port}/v1\n",
            encoding="utf-8",
        )
        server.posts = []
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            result = subprocess.run(
                [binary, "ask", "--json", "--trace", "--tools", "none", "--session-db", str(db),
                 "-p", "fixture-local:fixture", PROMPT],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
            )
        finally:
            server.shutdown()
            worker.join()
        assert [path for path, _ in server.posts] == [CHAT_PATH], server.posts
        request = server.posts[0][1]
        assert request["stream"] is True and not request.get("tools"), request
        assert request["messages"][-1] == {"role": "user", "content": PROMPT}, request

    assert result.returncode > 0, (result.returncode, result.stdout, result.stderr)
    assert not list(root.glob("sessions.db*")), "failed turn created session storage"
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    kinds = [row["type"] for row in rows]
    assert not any(kind.startswith("tool.") for kind in kinds), rows
    usage, = (row for row in rows if row["type"] == "usage")
    error, = (row for row in rows if row["type"] == "error")
    stats, = (row for row in rows if row["type"] == "stats")
    assert "tools are disabled" in error["message"].lower(), error
    assert kinds.index("usage") < kinds.index("error") < kinds.index("stats"), kinds
    assert kinds[-2:] == ["stats", "done"] and rows[-1]["tokens"] == TOKENS[1], rows
    seq = [row["seq"] for row in rows]
    assert seq == list(range(seq[0], seq[0] + len(seq))), seq
    for row in (usage, stats):
        counts = [row["input_tokens"], row["output_tokens"]]
        assert all(type(n) is int for n in counts) and tuple(counts) == TOKENS, row
    assert stats["llm_calls"] == 1 and stats["tool_calls"] == 0, stats
    for sentinel in (NOTE_NAME, NOTE_TEXT, CALL_ID):
        assert sentinel not in result.stdout and sentinel not in result.stderr, "tool data leaked"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory(prefix="a43-tool-denied-") as tmp:
        check(sys.argv[1], Path(tmp).resolve())
    print("OK: denied tool leaves only measured usage, no dispatch or saved session")
