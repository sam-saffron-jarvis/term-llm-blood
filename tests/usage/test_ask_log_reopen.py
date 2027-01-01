#!/usr/bin/env python3
"""Run: python3 -B tests/usage/test_ask_log_reopen.py /absolute/path/to/term-llm."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading


MODEL = "fixture-local"
QUESTION = "How many apples are in the fixture?"
ANSWER = "The fixture contains three apples."
INPUT, OUTPUT = 120, 30


class OllamaFixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.posts.append(self.path)
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 65536:
            self.send_error(400)
            return
        body = json.loads(self.rfile.read(size))
        if (self.path != "/v1/chat/completions" or body.get("model") != MODEL
                or not any(m.get("role") == "user" and m.get("content") == QUESTION
                           for m in body.get("messages", []))):
            self.send_error(400)
            return
        frames = [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ANSWER},
                          "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": INPUT, "completion_tokens": OUTPUT,
                       "total_tokens": INPUT + OUTPUT}},
        ]
        payload = "".join(
            "data: " + json.dumps({"id": "fixture", "object": "chat.completion.chunk",
                                   "model": MODEL, **frame}) + "\n\n"
            for frame in frames
        ).encode() + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def readonly(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def canonical_row(path):
    with readonly(path) as db:
        assert db.execute("SELECT id, version FROM schema_version").fetchall() == [(1, 87)]
        rows = db.execute(
            "SELECT number, id, mode, input_tokens, output_tokens FROM main.sessions"
        ).fetchall()
    assert len(rows) == 1, rows
    number, session_id, mode, input_tokens, output_tokens = rows[0]
    assert number > 0 and session_id and mode == "ask", rows
    assert type(input_tokens) is type(output_tokens) is int, rows
    return number, session_id, input_tokens, output_tokens


def legacy_snapshot(path):
    with readonly(path) as db:
        schema = db.execute(
            "SELECT type, name, sql FROM main.sqlite_schema ORDER BY type, name"
        ).fetchall()
        tables = {name for kind, name, _ in schema if kind == "table"}
        assert tables == {"blood_sessions", "blood_turns"}, schema
        assert db.execute("PRAGMA application_id").fetchone() == (0x424C4453,)
        version = db.execute("PRAGMA user_version").fetchone()
        assert version == (1,), version
        sessions = db.execute("SELECT * FROM blood_sessions ORDER BY number").fetchall()
        turns = db.execute("SELECT * FROM blood_turns ORDER BY session_number, seq").fetchall()
        assert len(sessions) == len(turns) == 1, (sessions, turns)
        assert turns[0][3:5] == (QUESTION, ANSWER), turns
    return schema, version, sessions, turns


def ask(run, path):
    result = run("ask", "--session-db", path, "--tools", "none", "--json",
                 "-p", f"ollama:{MODEL}", QUESTION)
    events = [json.loads(line) for line in result.splitlines()]
    assert "".join(e["text"] for e in events if e["type"] == "text.delta") == ANSWER, events
    stats = [e for e in events if e["type"] == "stats"]
    assert len(stats) == 1 and events[-1]["type"] == "done", events
    counts = stats[0]["input_tokens"], stats[0]["output_tokens"]
    assert counts == (INPUT, OUTPUT), stats
    return counts


def show(run, path, number, session_id):
    args = ("sessions", "--session-db", path, "show", f"#{number}")
    text = run(*args)
    data = json.loads(run(*args, "--json"))
    meta = data["session"]
    assert (meta["number"], meta["id"]) == (number, session_id), meta
    assert [(m["role"], m["text_content"]) for m in data["messages"]] == [
        ("user", QUESTION), ("assistant", ANSWER)
    ], data
    transcript = [line for line in text.splitlines() if line.startswith(("user:", "assistant:"))]
    assert transcript == [f"user: {QUESTION}", f"assistant: {ANSWER}"], text
    return meta, [line for line in text.splitlines() if line.startswith("Tokens:")]


def check(executable, root, server):
    base = f"http://127.0.0.1:{server.server_port}"
    config = root / "config" / "term-llm"
    config.mkdir(parents=True)
    (config / "config.yaml").write_text(
        "default_provider: ollama\nproviders:\n  ollama:\n    type: ollama\n"
        f"    model: {MODEL}\n    base_url: {base}\n", encoding="utf-8"
    )
    env = {
        "PATH": os.defpath, "HOME": str(root), "XDG_CONFIG_HOME": str(config.parent),
        "XDG_DATA_HOME": str(root / "data"), "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_STATE_HOME": str(root / "state"), "TMPDIR": str(root), "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1", "OLLAMA_HOST": base,
        "http_proxy": base, "https_proxy": base, "no_proxy": "127.0.0.1",
    }

    def run(*args):
        result = subprocess.run(
            [executable, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=10,
        )
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        return result.stdout

    canonical = root / "v87.db"
    run("db", "init", "sessions", canonical)
    counts = ask(run, canonical)
    row = canonical_row(canonical)
    assert row[2:] == counts, (row, counts)
    meta, token_lines = show(run, canonical, *row[:2])
    shown_counts = meta["input_tokens"], meta["output_tokens"]
    assert all(type(count) is int for count in shown_counts), meta
    assert shown_counts == counts, meta
    assert token_lines == ["Tokens: 150 (input: 120, output: 30)"], token_lines
    assert canonical_row(canonical) == row
    # Force the visible-message projection and independently exercise omission
    # of an invalid scalar without replacing it with zero.
    with closing(sqlite3.connect(canonical)) as db:
        db.execute("UPDATE main.sessions SET status='error', input_tokens=-1 WHERE id=?", (row[1],))
        db.commit()
    meta, token_lines = show(run, canonical, *row[:2])
    assert "input_tokens" not in meta and meta["output_tokens"] == OUTPUT, meta
    assert token_lines == ["Tokens: unknown (input: unknown, output: 30)"], token_lines
    assert server.posts == ["/v1/chat/completions"], server.posts

    # An opted-in ask against a missing path creates the original Blood schema.
    legacy = root / "legacy.db"
    ask(run, legacy)
    before = legacy_snapshot(legacy)
    number, session_id = before[2][0][:2]
    meta, token_lines = show(run, legacy, number, session_id)
    assert "input_tokens" not in meta and "output_tokens" not in meta, meta
    assert not token_lines, token_lines
    assert legacy_snapshot(legacy) == before
    assert server.posts == ["/v1/chat/completions"] * 2, server.posts


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"Usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    executable = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="a43-reopen-") as tmp:
        with HTTPServer(("127.0.0.1", 0), OllamaFixture) as server:
            server.posts = []
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                check(executable, Path(tmp).resolve(), server)
            finally:
                server.shutdown()
                thread.join()
    print("OK: reopened v87 shows measured usage; legacy show leaves schema and transcript intact")


if __name__ == "__main__":
    main()
