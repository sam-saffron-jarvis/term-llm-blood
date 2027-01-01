#!/usr/bin/env python3
"""Check the Blood loop input contract with a private, synthetic Ollama endpoint.

Run with python3 -B tests/loop/test_loop_input.py /absolute/path/to/term-llm.
The strict predicate and file validation cases intentionally differ from Go.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


CAP = 512 * 1024
MARKER = "READY:COMPLETE"
DONE = f"--done-file=done.txt:{MARKER}"
ANSWER = "a48 input fixture reply"
COMPLETIONS = "/v1/chat/completions"


def event_stream():
    chunk = {"id": "a48-input", "object": "chat.completion.chunk", "model": "fixture"}
    events = [
        dict(chunk, choices=[{"index": 0, "delta": {"role": "assistant", "content": ANSWER},
                              "finish_reason": None}]),
        dict(chunk, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
    ]
    return b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events) + b"data: [DONE]\n\n"


def check(binary, root):
    env = {"PATH": "/usr/bin:/bin", "TERM": "dumb", "LC_ALL": "C.UTF-8",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                      ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
                      ("TMPDIR", "tmp")):
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir(mode=0o700)
    work = root / "work"
    work.mkdir(mode=0o700)
    requests = []
    response = event_stream()

    class Stub(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append((self.command, self.path, b""))
            self.send_error(404)

        do_HEAD = do_GET

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != COMPLETIONS or not 0 < length <= 2 * CAP:
                requests.append((self.command, self.path, b""))
                self.send_error(400)
                return
            body = self.rfile.read(length)
            requests.append((self.command, self.path, body))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    def run(*args):
        return subprocess.run(
            [str(binary), "loop", "--no-session", "--no-search", "--max", "1",
             "-p", "ollama:fixture", *args],
            cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )

    def rejects(label, *args):
        result = run(*args)
        assert result.returncode > 0 and result.stderr, (label, result)
        assert not requests, f"{label}: invalid input contacted the provider"

    with HTTPServer(("127.0.0.1", 0), Stub) as server:
        config.write_text(
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    model: fixture\n"
            f"    base_url: http://127.0.0.1:{server.server_port}\n"
            "tools:\n"
            "  enabled: []\n",
            encoding="utf-8",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            done = work / "done.txt"
            marker_bytes = MARKER.encode("utf-8")
            done.write_bytes(b"x" * (CAP - len(marker_bytes)) + marker_bytes)
            result = run(DONE, "valid prompt")
            assert result.returncode == 0, result
            assert b"Done condition met after 0 iterations" in result.stderr, result
            assert not requests, "already complete: contacted the provider"

            rejects("no predicate", "valid prompt")
            rejects("predicate missing its value", "valid prompt", "--done-file")
            rejects("predicate without colon", "--done-file=done.txt", "valid prompt")
            rejects("predicate without path", "--done-file=:READY", "valid prompt")
            rejects("predicate without marker", "--done-file=done.txt:", "valid prompt")
            rejects("no prompt despite complete predicate", DONE)
            rejects("blank prompt despite complete predicate", DONE, " ", "\t\n")

            done.write_bytes(marker_bytes + b"x" * (CAP + 1 - len(marker_bytes)))
            rejects("oversized predicate containing the marker", DONE, "valid prompt")
            done.write_text("READY\n", encoding="utf-8")
            (work / "large.txt").write_bytes(b"x" * (CAP + 1))
            rejects("oversized inline file", DONE, "{{large.txt}}")
            (work / "half.txt").write_bytes(b"x" * (CAP // 2))
            rejects("oversized aggregate", DONE, "{{half.txt}} {{half.txt}}")
            (work / "invalid.txt").write_bytes(b"invalid UTF-8: \xc3\x28")
            rejects("invalid UTF-8 inline file", DONE, "{{invalid.txt}}")
            (work / "nul.txt").write_bytes(b"embedded\x00NUL")
            rejects("inline file with NUL", DONE, "{{nul.txt}}")

            # A prefix-only marker must not complete the loop, and a second
            # readable template named by file content must remain literal.
            outer = "café {{inner.txt}} 雪"
            (work / "outer.txt").write_text(outer, encoding="utf-8")
            (work / "inner.txt").write_text("incorrect recursive expansion", encoding="utf-8")
            expected = "Before " + outer + " after {{"
            for predicate in (DONE, f"--done-file=missing.txt:{MARKER}"):
                before = len(requests)
                result = run(predicate, "Before", "{{ outer.txt }}", "after {{")
                assert result.returncode == 0 and ANSWER.encode() in result.stdout, result
                assert len(requests) == before + 1, f"{predicate}: expected one completion"
                method, path, body = requests[-1]
                assert (method, path) == ("POST", COMPLETIONS), (method, path)
                messages = json.loads(body)["messages"]
                users = [message["content"] for message in messages if message["role"] == "user"]
                assert users == [expected], users
        finally:
            server.shutdown()
            thread.join(timeout=5)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="a48-input-") as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print("OK: loop enforces predicate and prompt input boundaries and expands files once")
