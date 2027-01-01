#!/usr/bin/env python3
"""A43: opt-in ask stats on native Blood, without Go's text pricing path.

Run with python3 -B tests/usage/test_ask_log_stats.py /absolute/path/to/blood-term-llm.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading


MODEL = "fixture-local"
QUESTION = "fixture question"
ANSWER = "fixture reply"
COUNTS = (120, 30)
INFERENCE = "/v1/chat/completions"
SUMMARY = re.compile(
    r"(?:Stats: )?elapsed (?:[0-9]+(?:\.[0-9]+)?[ \t]*(?:ns|[µμu]s|ms|s|m|h))+"
    r"[ \t]*·[ \t]*([0-9]+) in → ([0-9]+) out[ \t]*·[ \t]*1 call"
)
STATS_MARKER = re.compile(r"\belapsed\s|\bin\s*→|\b[0-9]+ calls?\b")


class OllamaFixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.requests.append(self.path)
        if self.path != INFERENCE:
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024 * 1024:
                raise ValueError("invalid fixture request size")
            request = json.loads(self.rfile.read(size))
            assert request["model"] == MODEL and request["stream"] is True
            assert any(m["role"] == "user" and QUESTION in m["content"]
                       for m in request["messages"])
        except (AssertionError, KeyError, OSError, TypeError, ValueError):
            self.send_error(400, "unexpected fixture request")
            return

        header = {"id": "stats-fixture", "model": MODEL, "object": "chat.completion.chunk"}
        frames = [
            dict(header, choices=[{"index": 0, "delta": {"role": "assistant", "content": ANSWER},
                                   "finish_reason": None}]),
            dict(header, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
        ]
        if self.server.counts is not None:
            inp, out = self.server.counts
            frames[-1]["usage"] = {"prompt_tokens": inp, "completion_tokens": out,
                                    "total_tokens": inp + out}
        payload = ("".join(f"data: {json.dumps(row)}\n\n" for row in frames)
                   + "data: [DONE]\n\n").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def check(binary, root, server):
    env = {"TERM": "dumb", "NO_COLOR": "1", "LC_ALL": "C.UTF-8",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                      ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
                      ("TMPDIR", "tmp"), ("PATH", "bin")):
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)

    base = f"http://127.0.0.1:{server.server_port}"
    env.update(OLLAMA_HOST=base, HTTP_PROXY=base, HTTPS_PROXY=base, ALL_PROXY=base,
               NO_PROXY="127.0.0.1")
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
    config.mkdir()
    (config / "config.yaml").write_text(
        "default_provider: ollama\nproviders:\n  ollama:\n    type: ollama\n"
        f"    model: {MODEL}\n    base_url: {base}\n", encoding="utf-8")

    def ask(*flags, counts=COUNTS, valid=True):
        server.counts = counts
        start = len(server.requests)
        result = subprocess.run(
            [str(binary), "ask", "--no-session", "--tools", "none", "--no-spinner",
             "-p", f"ollama:{MODEL}", *flags, QUESTION],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", timeout=15,
        )
        evidence = (flags, result.returncode, result.stdout, result.stderr)
        assert (result.returncode == 0 if valid else result.returncode > 0), evidence
        expected_requests = [INFERENCE] if valid else []
        assert server.requests[start:] == expected_requests, (evidence, server.requests[start:])
        return result

    for flags, counts in ((["--stats"], COUNTS), (["--stats=true"], (17, 7)), (["--stats"], (0, 0))):
        result = ask(*flags, counts=counts)
        assert result.stdout == ANSWER + "\n", result.stdout
        lines = [line for line in result.stderr.splitlines() if STATS_MARKER.search(line)]
        assert len(lines) == 1, result.stderr
        match = SUMMARY.fullmatch(lines[0])
        assert match and tuple(map(int, match.groups())) == counts, result.stderr

    result = ask("--stats", counts=None)
    assert result.stdout == ANSWER + "\n", result.stdout
    lines = [line for line in result.stderr.splitlines() if STATS_MARKER.search(line)]
    assert len(lines) == 1 and lines[0].endswith(" · usage unknown · 1 call"), result.stderr

    for flags in ((), ("--stats=false",), ("--stats", "--stats=false")):
        result = ask(*flags)
        assert result.stdout == ANSWER + "\n", result.stdout
        assert not STATS_MARKER.search(result.stderr), result.stderr

    result = ask("--stats", "--json")
    assert result.stdout.endswith("\n"), result.stdout
    assert not STATS_MARKER.search(result.stderr), result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert not any(row["type"] == "error" for row in rows), rows
    assert "".join(row["text"] for row in rows if row["type"] == "text.delta") == ANSWER, rows
    assert [row["type"] for row in rows[-2:]] == ["stats", "done"], rows
    stats = [row for row in rows if row["type"] == "stats"]
    assert len(stats) == 1, rows
    assert (stats[0]["input_tokens"], stats[0]["output_tokens"]) == COUNTS, stats
    assert (stats[0]["llm_calls"], stats[0]["tool_calls"]) == (1, 0), stats
    assert type(stats[0]["duration_ms"]) is int and stats[0]["duration_ms"] >= 0, stats

    result = ask("--stats=invalid", valid=False)
    assert not result.stdout, result.stdout
    assert "invalid boolean" in result.stderr and "--stats" in result.stderr, result.stderr


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/blood-term-llm")
    executable = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="a43-stats-") as tmp, HTTPServer(
        ("127.0.0.1", 0), OllamaFixture
    ) as fixture:
        fixture.requests = []
        worker = threading.Thread(target=fixture.serve_forever, daemon=True)
        worker.start()
        try:
            check(executable, Path(tmp), fixture)
        finally:
            fixture.shutdown()
            worker.join()
    print("OK: ask --stats prints measured counts only on opt-in text runs")
