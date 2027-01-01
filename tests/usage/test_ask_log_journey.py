#!/usr/bin/env python3
"""A43/g30+g03: one measured Ollama ask through JSONL and v87 storage."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading


MODEL = "fixture-local"
QUESTION = "fixture question"
REPLY = "fixture reply"
INPUT, OUTPUT = 120, 30
NATIVE, COMPAT = "/api/chat", "/v1/chat/completions"
SCHEMA = Path(__file__).resolve().parents[2] / "src/internal/sqliteutil/schema.inc"
# The generated array uses only these JSON-compatible C escapes. Reject any
# other syntax rather than attempting to interpret arbitrary C expressions.
LITERAL = re.compile(r'("(?:[^"\\\x00-\x1f]|\\["\\nrt])*")(;?)')


def seed(path):
    lines = SCHEMA.read_text(encoding="utf-8").splitlines()
    start = lines.index("static const char ddl_sessions[]=") + 1
    end = lines.index("static const char req_sessions[]=", start)
    ddl = []
    for i in range(start, end):
        match = LITERAL.fullmatch(lines[i])
        if not match or bool(match[2]) != (i == end - 1):
            raise ValueError(f"invalid ddl_sessions literal at line {i + 1}")
        ddl.append(json.loads(match[1]))

    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("BEGIN;\n" + "".join(ddl) + "\nCOMMIT;")
        assert db.execute("SELECT id, version FROM schema_version").fetchall() == [(1, 87)]
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)


def frame(value):
    return json.dumps(value).encode("utf-8")


class OllamaFixture(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *_):
        pass

    def respond(self, media_type, payload):
        self.send_response(200)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.path not in ("/api/show", NATIVE, COMPAT):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 256 * 1024:
                raise ValueError("unexpected request size")
            body = json.loads(self.rfile.read(length))
        except (ValueError, TimeoutError):
            self.send_error(400)
            return

        if self.path == "/api/show":
            self.respond("application/json", frame({
                "capabilities": ["completion"],
                "model_info": {"fixture.context_length": 8192},
            }))
            return

        self.server.inferences.append(body)
        if self.path == NATIVE:
            self.respond("application/x-ndjson", frame({
                "model": MODEL, "message": {"role": "assistant", "content": REPLY},
                "done": True, "done_reason": "stop",
                "prompt_eval_count": INPUT, "eval_count": OUTPUT,
            }) + b"\n")
        else:
            chunk = {"id": "fixture", "object": "chat.completion.chunk", "model": MODEL}
            text = {**chunk, "choices": [{"index": 0, "finish_reason": None,
                                         "delta": {"role": "assistant", "content": REPLY}}]}
            stop = {**chunk, "choices": [{"index": 0, "finish_reason": "stop", "delta": {}}],
                    "usage": {"prompt_tokens": INPUT, "completion_tokens": OUTPUT,
                              "total_tokens": INPUT + OUTPUT}}
            self.respond("text/event-stream", b"".join(
                b"data: " + frame(event) + b"\n\n" for event in (text, stop)
            ) + b"data: [DONE]\n\n")


def ask(exe, root, db_path):
    with HTTPServer(("127.0.0.1", 0), OllamaFixture) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        env = {key: str(root / name) for key, name in {
            "HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache",
            "XDG_DATA_HOME": "data", "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "run",
            "TMPDIR": "tmp", "PATH": "bin", "PWD": "work",
        }.items()}
        for directory in env.values():
            Path(directory).mkdir(mode=0o700)
        env.update(TERM="dumb", LC_ALL="C.UTF-8", TERM_LLM_SKIP_UPDATE_CHECK="1",
                   GIT_CONFIG_NOSYSTEM="1", OLLAMA_HOST=base,
                   NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[name] = env[name.lower()] = base
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        # Go does not recognize the Blood `--tools none` sentinel. Disable
        # tools through shared config, and check the request has no tools.
        config.write_text(
            "default_provider: ollama\ntools:\n  enabled: []\nskills:\n  enabled: false\n"
            f"providers:\n  ollama:\n    model: {MODEL}\n    base_url: {base}\n",
            encoding="utf-8",
        )
        env["TERM_LLM_CONFIG"] = str(config)
        argv = [str(exe), "ask", "-p", f"ollama:{MODEL}", "--no-search",
                "--session-db", str(db_path), "--json", QUESTION]

        server.inferences = []
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            result = subprocess.run(argv, cwd=env["PWD"], env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, encoding="utf-8", timeout=15)
        finally:
            server.shutdown()
            thread.join()

        assert result.returncode == 0, (result.returncode, result.stderr, result.stdout)
        assert len(server.inferences) == 1, ("expected one inference", server.inferences)
        request, = server.inferences
        assert request["model"] == MODEL and request["stream"] is True, request
        assert request.get("tools") in (None, []), request
        user_content = [message["content"] for message in request["messages"]
                        if message["role"] == "user"]
        assert user_content in ([QUESTION], [[{"type": "text", "text": QUESTION}]]), user_content
        return result.stdout


def count_pair(event):
    values = event.get("input_tokens"), event.get("output_tokens")
    assert all(type(value) is int for value in values), event
    return values


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a43-usage-", dir="/tmp") as temporary:
        root = Path(temporary)
        db_path = root / "sessions.db"
        seed(db_path)
        stdout = ask(exe, root, db_path)
        events = [json.loads(line) for line in stdout.splitlines()]
        kinds = [event["type"] for event in events]
        assert "error" not in kinds, events
        assert "".join(event["text"] for event in events if event["type"] == "text.delta") == REPLY, events
        assert kinds.count("stats") == 1 and kinds.count("done") == 1, kinds
        stats = kinds.index("stats")
        done = kinds.index("done")
        assert count_pair(events[stats]) == (INPUT, OUTPUT), events[stats]

        # Read the actual durable scalar values, not another CLI's projection.
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("""
                SELECT mode, model, input_tokens, output_tokens,
                       typeof(input_tokens), typeof(output_tokens)
                FROM main.sessions
            """).fetchall()
        assert rows == [("ask", MODEL, INPUT, OUTPUT, "integer", "integer")], (
            "durable v87 session usage", rows,
        )

        assert kinds.count("usage") == 1, kinds
        usage = kinds.index("usage")
        assert usage < stats < done, kinds
        assert count_pair(events[usage]) == (INPUT, OUTPUT), events[usage]
        assert isinstance(events[usage].get("ts"), str) and events[usage]["ts"], events[usage]
        seq = [event["seq"] for event in events]
        assert all(type(number) is int for number in seq), seq
        assert seq == list(range(seq[0], seq[0] + len(seq))), seq


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_ask_log_journey.py /absolute/path/to/term-llm")
    journey(Path(sys.argv[1]))
    print("OK: measured Ollama usage agrees across the JSONL stream and v87 session")
