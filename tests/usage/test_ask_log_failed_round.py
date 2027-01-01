#!/usr/bin/env python3
"""Run: python3 -B tests/usage/test_ask_log_failed_round.py /absolute/path/to/term-llm."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread


QUESTION = "Synthetic A43 failed-round question."
ANSWER = "Synthetic A43 streamed reply."
RAW_MARKER = "A43-RAW-MALFORMED-FRAME"
COUNTS = (120, 30)


def sse(event):
    return b"data: " + json.dumps(event).encode("utf-8") + b"\n\n"


def provisional_stream():
    chunk = {"id": "fixture-a43", "object": "chat.completion.chunk", "model": "fixture"}
    return b"".join((
        sse(dict(chunk, choices=[{"index": 0, "delta": {"role": "assistant", "content": ANSWER},
                                  "finish_reason": None}])),
        sse(dict(chunk, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])),
        sse(dict(chunk, choices=[], usage={"prompt_tokens": COUNTS[0], "completion_tokens": COUNTS[1]})),
    ))


def seed_v87(path):
    schema = Path(__file__).resolve().parents[2] / "src/internal/sqliteutil/schema.inc"
    _, declaration, literals = schema.read_text(encoding="utf-8").partition(
        "static const char ddl_sessions[]=\n"
    )
    assert declaration, "missing v87 schema fixture"
    fragments = []
    for line in literals.splitlines():
        last = line.endswith(";")
        fragment = json.loads(line[:-1] if last else line)
        assert isinstance(fragment, str), "expected a schema string literal"
        fragments.append(fragment)
        if last:
            break
    else:
        raise AssertionError("unterminated v87 schema fixture")
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("".join(fragments))
        assert db.execute("SELECT version FROM schema_version").fetchall() == [(87,)]


def token_counts(event):
    return event["input_tokens"], event["output_tokens"]


def check_run(binary, root, label, tail, error, short_http=False):
    stream = provisional_stream() + tail
    requests = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536:
                self.send_error(400)
                return
            requests.append(json.loads(self.rfile.read(size)))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(stream) + int(short_http)))
            self.end_headers()
            self.wfile.write(stream)

    dirs = {key: str(root / name) for key, name in (
        ("HOME", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"), ("XDG_STATE_HOME", "state"), ("TMPDIR", "tmp"),
    )}
    for directory in dirs.values():
        Path(directory).mkdir(parents=True, mode=0o700)
    env = dict(dirs, PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", TERM="dumb", NO_COLOR="1",
               TERM_LLM_SKIP_UPDATE_CHECK="1")
    config = Path(dirs["XDG_CONFIG_HOME"]) / "term-llm"
    config.mkdir()
    db_path = root / "sessions.db"
    seed_v87(db_path)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        (config / "config.yaml").write_text(
            "default_provider: ollama\n"
            "tools:\n  enabled: []\nskills:\n  enabled: false\n"
            "providers:\n  ollama:\n    model: fixture\n"
            f"    base_url: http://127.0.0.1:{server.server_port}\n",
            encoding="utf-8",
        )
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            result = subprocess.run(
                [str(binary), "ask", "-p", "ollama:fixture", "--tools", "none", "--json",
                 "--session-db", str(db_path), QUESTION],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=15,
            )
        finally:
            server.shutdown()
            thread.join()

    assert len(requests) == 1, (label, "expected exactly one inference POST")
    request, = requests
    assert request["stream"] is True and request["model"] == "fixture", label
    assert [msg["content"] for msg in request["messages"] if msg["role"] == "user"] == [QUESTION], label
    assert RAW_MARKER not in result.stdout + result.stderr, (label, "raw SSE leaked")

    events = [json.loads(line) for line in result.stdout.splitlines()]
    types = [event["type"] for event in events]
    assert types[0] == "session.started" and types[-2:] == ["stats", "done"], (label, types)
    seqs = [event["seq"] for event in events]
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs))), (label, seqs)
    assert "".join(e["text"] for e in events if e["type"] == "text.delta") == ANSWER, label
    stats = events[-2]
    assert stats["llm_calls"] == 1 and stats["tool_calls"] == 0, (label, stats)
    usages = [e for e in events if e["type"] == "usage"]
    errors = [e for e in events if e["type"] == "error"]

    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        sessions = db.execute("SELECT mode,input_tokens,output_tokens FROM main.sessions").fetchall()
        messages = db.execute("SELECT role,text_content FROM main.messages ORDER BY sequence").fetchall()
    if error is None:
        assert result.returncode == 0 and not errors, (label, result.returncode, result.stderr, errors)
        usage, = usages
        assert token_counts(usage) == COUNTS and usage["seq"] < stats["seq"], (label, usage, stats)
        assert token_counts(stats) == COUNTS and events[-1]["tokens"] == COUNTS[1], (label, events)
        assert sessions == [("ask", *COUNTS)], (label, sessions)
        assert messages == [("user", QUESTION), ("assistant", ANSWER)], (label, messages)
    else:
        assert result.returncode > 0, (label, result.returncode)
        assert types[-3] == "error" and len(errors) == 1, (label, types)
        assert errors[0]["message"] == error, (label, errors)
        assert not usages, (label, "failed transfer emitted usage", usages)
        assert token_counts(stats) == (0, 0) and events[-1]["tokens"] == 0, (label, events)
        assert not sessions and not messages, (label, "failed exchange was saved")


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    malformed = b'data: {"choices":["' + RAW_MARKER.encode("ascii") + b'"\n\n'
    with tempfile.TemporaryDirectory(prefix="a43-failed-round-", dir="/tmp") as tmp:
        root = Path(tmp).resolve()
        check_run(binary, root / "control", "control", b"data: [DONE]\n\n", None)
        check_run(binary, root / "malformed", "malformed", malformed, "malformed ask stream event")
        check_run(binary, root / "truncated", "truncated", b"", "incomplete ask stream")
        check_run(binary, root / "short-http", "short-http", b"data: [DONE]\n\n",
                  "malformed HTTP response", short_http=True)
    print("OK: provisional counters commit only when the SSE transfer completes")


if __name__ == "__main__":
    main()
