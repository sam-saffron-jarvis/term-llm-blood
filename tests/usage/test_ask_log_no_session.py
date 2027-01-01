"""Measured JSON ask must not write a session when --no-session is explicit."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


MODEL = "fixture-local"
QUESTION = "no-session fixture question"
REPLY = "no-session fixture reply"
COUNTS = (120, 30)


class OllamaFixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/api/show":
            content_type = "application/json"
            reply = json.dumps({"capabilities": ["completion"],
                                "model_info": {"fixture.context_length": 8192}})
        elif self.path == "/api/chat":
            content_type = "application/x-ndjson"
            reply = json.dumps({"model": MODEL, "done": True, "done_reason": "stop",
                                "message": {"role": "assistant", "content": REPLY},
                                "prompt_eval_count": COUNTS[0], "eval_count": COUNTS[1]}) + "\n"
        elif self.path == "/v1/chat/completions":
            content_type = "text/event-stream"
            envelope = {"id": "fixture", "object": "chat.completion.chunk", "model": MODEL}
            chunks = [
                dict(envelope, choices=[{"index": 0, "finish_reason": None,
                                         "delta": {"role": "assistant", "content": REPLY}}]),
                dict(envelope, choices=[{"index": 0, "finish_reason": "stop", "delta": {}}]),
                dict(envelope, choices=[], usage={"prompt_tokens": COUNTS[0],
                                                 "completion_tokens": COUNTS[1],
                                                 "total_tokens": sum(COUNTS)}),
            ]
            reply = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        else:
            self.send_error(404)
            return
        body = reply.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def seed_v87(path):
    # Decode only the checked-in schema's adjacent quoted string literals.
    source = Path(__file__).resolve().parents[2] / "src/internal/sqliteutil/schema.inc"
    _, marker, tail = source.read_text(encoding="utf-8").partition("static const char ddl_sessions[]=\n")
    assert marker, "missing v87 fixture DDL"
    sql = []
    for line in tail.splitlines():
        last = line.endswith(";")
        literal = line[:-1] if last else line
        assert literal.startswith('"') and literal.endswith('"'), "invalid fixture DDL literal"
        sql.append(json.loads(literal))
        if last:
            break
    else:
        raise AssertionError("unterminated v87 fixture DDL")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("".join(sql))
        assert db.execute("SELECT version FROM schema_version").fetchone() == (87,)
        db.execute("""INSERT INTO sessions (id, number, name, provider, model, mode,
                                          input_tokens, output_tokens)
                      VALUES ('fixture-existing', 1, 'sentinel', 'ollama', ?, 'ask', 11, 22)""",
                   (MODEL,))


def assert_measured_ask(binary, root, env, path):
    result = subprocess.run(
        [str(binary), "ask", "-p", f"ollama:{MODEL}", "--tools", "none", "--no-session",
         "--session-db", str(path), "--json", QUESTION],
        cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert "".join(e["text"] for e in events if e["type"] == "text.delta") == REPLY, events
    kinds = [event["type"] for event in events]
    assert "error" not in kinds, events
    assert kinds.count("usage") == kinds.count("stats") == kinds.count("done") == 1, events
    assert kinds.index("usage") < kinds.index("stats") < kinds.index("done") == len(events) - 1, events
    for event in (events[kinds.index("usage")], events[kinds.index("stats")]):
        counts = (event["input_tokens"], event["output_tokens"])
        assert all(type(count) is int for count in counts) and counts == COUNTS, event
    assert events[-1]["tokens"] == COUNTS[1], events[-1]


def file_snapshot(path):
    stat = path.stat()
    # Ignore atime: reading the baseline is part of the fixture itself.
    return path.read_bytes(), stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns


def exercise(binary):
    with TemporaryDirectory(prefix="a43-no-session-") as directory, \
            ThreadingHTTPServer(("127.0.0.1", 0), OllamaFixture) as server:
        root = Path(directory)
        host = f"http://127.0.0.1:{server.server_port}"
        env = {"HOME": str(root), "PATH": "/usr/bin:/bin", "TERM": "dumb", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "OLLAMA_HOST": host,
               "HTTP_PROXY": host, "HTTPS_PROXY": host, "ALL_PROXY": host,
               "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
                    "XDG_RUNTIME_DIR", "TMPDIR"):
            private = root / key.lower()
            private.mkdir(mode=0o700)
            env[key] = str(private)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.write_text(f"default_provider: ollama\nproviders:\n  ollama:\n    type: ollama\n"
                          f"    model: {MODEL}\n    base_url: {host}\n", encoding="utf-8")
        db_dir = root / "explicit"
        db_dir.mkdir()
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            assert_measured_ask(binary, root, env, db_dir / "missing.db")
            assert not list(db_dir.iterdir()), "--no-session created a database or sidecar"

            existing = db_dir / "existing.db"
            seed_v87(existing)
            before = file_snapshot(existing)
            assert set(db_dir.iterdir()) == {existing}, "unexpected seed database sidecar"
            assert_measured_ask(binary, root, env, existing)
            assert set(db_dir.iterdir()) == {existing}, "--no-session created a database sidecar"
            assert file_snapshot(existing) == before, "--no-session mutated the existing v87 database"
        finally:
            server.shutdown()
            worker.join()
    print("PASS measured no-session ask with missing and existing v87 database paths")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    exercise(Path(sys.argv[1]))
