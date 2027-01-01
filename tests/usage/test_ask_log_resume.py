#!/usr/bin/env python3
"""A43: a resumed ask adds its measured delta to exactly one v87 session."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread


MODEL = "fixture-local"
TURNS = (
    ("A43 orchard question", "A43 orchard answer", (120, 30)),
    ("A43 meadow question", "A43 meadow answer", (205, 11)),
    ("A43 woodland question", "A43 woodland answer", None),
    ("A43 river question", "A43 river answer", (0, 0)),
)
SCHEMA = Path(__file__).resolve().parents[2] / "src/internal/sqliteutil/schema.inc"


def seed(path):
    # Read only the checked-in v87 DDL; its C literals use JSON escapes.
    _, marker, tail = SCHEMA.read_text(encoding="utf-8").partition(
        "static const char ddl_sessions[]=\n"
    )
    assert marker, "missing v87 schema declaration"
    fragments = []
    for line in tail.splitlines():
        last = line.endswith(";")
        fragment = json.loads(line[:-1] if last else line)
        assert isinstance(fragment, str), "expected a schema string literal"
        fragments.append(fragment)
        if last:
            path.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(path)) as db:
                db.executescript("".join(fragments))
            return
    raise AssertionError("unterminated v87 schema declaration")


def readback(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT version FROM schema_version").fetchall() == [(87,)]
        sessions = db.execute(
            "SELECT id, mode, input_tokens, output_tokens, "
            "typeof(input_tokens), typeof(output_tokens) FROM main.sessions"
        ).fetchall()
        dialogue = db.execute(
            "SELECT id, session_id, sequence, role, text_content FROM main.messages "
            "WHERE role IN ('user', 'assistant') ORDER BY sequence, id"
        ).fetchall()
    return sessions, dialogue


def check(binary):
    requests = []

    class Peer(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 64 * 1024:
                self.send_error(400)
                return
            request = json.loads(self.rfile.read(length))
            if self.path == "/api/show":
                self.send_body("application/json", json.dumps({
                    "capabilities": ["completion"],
                    "model_info": {"fixture.context_length": 8192},
                }))
                return
            if self.path not in ("/api/chat", "/v1/chat/completions"):
                self.send_error(404)
                return
            index = len(requests)
            requests.append(tuple(
                (message["role"], message["content"]) for message in request["messages"]
                if message["role"] in ("user", "assistant")
            ))
            if index >= len(TURNS):
                self.send_error(400)
                return
            _, answer, measured = TURNS[index]
            if self.path == "/api/chat":
                usage = {} if measured is None else dict(
                    prompt_eval_count=measured[0], eval_count=measured[1],
                )
                self.send_body("application/x-ndjson", json.dumps({
                    "model": MODEL,
                    "message": {"role": "assistant", "content": answer},
                    "done": True,
                    "done_reason": "stop",
                    **usage,
                }) + "\n")
                return
            chunk = {"id": "a43-resume", "model": MODEL, "object": "chat.completion.chunk"}
            frames = [
                {**chunk, "choices": [{"index": 0, "delta": {
                    "role": "assistant", "content": answer,
                }, "finish_reason": None}]},
                {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
            if measured is not None:
                frames[-1]["usage"] = {"prompt_tokens": measured[0],
                                       "completion_tokens": measured[1],
                                       "total_tokens": sum(measured)}
            self.send_body("text/event-stream", "".join(
                f"data: {json.dumps(frame)}\n\n" for frame in frames
            ) + "data: [DONE]\n\n")

        def send_body(self, kind, body):
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with tempfile.TemporaryDirectory(prefix="a43-resume-") as tmp, \
            HTTPServer(("127.0.0.1", 0), Peer) as peer:
        root = Path(tmp).resolve()
        origin = f"http://127.0.0.1:{peer.server_port}"
        env = {"TERM": "dumb", "NO_COLOR": "1", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "OLLAMA_HOST": origin,
               "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        # Do not inherit real credentials, configuration, or proxy settings.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        for key, name in (("HOME", "home"), ("PATH", "bin"), ("TMPDIR", "tmp"),
                          ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
                          ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                          ("XDG_RUNTIME_DIR", "runtime")):
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        config = root / "config" / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        config.write_text(f"""default_provider: ollama:{MODEL}
providers:
  ollama:
    type: ollama
    model: {MODEL}
    base_url: {origin}
sessions:
  enabled: true
""", encoding="utf-8")
        config.chmod(0o600)
        env["TERM_LLM_CONFIG"] = str(config)
        db_path = root / "history.db"
        seed(db_path)
        assert readback(db_path) == ([], [])

        def ask(index, *options):
            question, answer, measured = TURNS[index]
            args = ("ask", "-p", f"ollama:{MODEL}", "--tools", "none",
                    "--session-db", str(db_path), "--json", *options, question)
            result = subprocess.run([str(binary), *args], cwd=root, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    encoding="utf-8", timeout=15)
            assert result.returncode == 0, (index, result.returncode, result.stderr)
            events = [json.loads(line) for line in result.stdout.splitlines()]
            kinds = [event["type"] for event in events]
            assert kinds[-2:] == ["stats", "done"] and "error" not in kinds, kinds
            assert kinds.count("stats") == kinds.count("done") == 1, kinds
            usage = [event for event in events[:-2] if event["type"] == "usage"]
            assert len(usage) == (0 if measured is None else 1), kinds
            visible = "".join(event["text"] for event in events if event["type"] == "text.delta")
            assert visible == answer, (index, visible)
            totals = (0, 0) if measured is None else measured
            for event in (*usage, events[-2]):
                assert (event["input_tokens"], event["output_tokens"]) == totals, (index, event)
            assert events[-2]["llm_calls"] == 1, (index, events[-2])
            assert events[-1]["tokens"] == totals[1], (index, events[-1])

        server = Thread(target=peer.serve_forever, kwargs={"poll_interval": 0.05})
        server.start()
        try:
            ask(0)
            initial, previous = readback(db_path)
            assert len(initial) == 1 and initial[0][0], initial
            session_id = initial[0][0]
            assert initial == [(session_id, "ask", 120, 30, "integer", "integer")], initial

            # '=' is significant: bare --resume does not consume the prompt.
            ask(1, f"--resume={session_id}")
            final, added = readback(db_path)
            assert final == [(session_id, "ask", 325, 41, "integer", "integer")], final

            # Seed unknown prior totals, as permitted by the v87 schema. Both
            # resumes must append dialogue, but only measured zero updates totals.
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("UPDATE main.sessions SET input_tokens=NULL, output_tokens=NULL WHERE id=?",
                           (session_id,))
            ask(2, f"--resume={session_id}")
            missing, unmeasured = readback(db_path)
            assert missing == [(session_id, "ask", None, None, "null", "null")], missing
            ask(3, f"--resume={session_id}")
            zero, dialogue = readback(db_path)
            assert zero == [(session_id, "ask", 0, 0, "integer", "integer")], zero
        finally:
            peer.shutdown()
            server.join()

        expected = tuple(row for question, answer, _ in TURNS
                         for row in (("user", question), ("assistant", answer)))
        assert len(previous) == 2 and added[:2] == previous, (previous, added)
        assert len(added) == 4 and unmeasured[:4] == added, (added, unmeasured)
        assert len(unmeasured) == 6 and dialogue[:6] == unmeasured, (unmeasured, dialogue)
        assert all(row[1] == session_id for row in dialogue), dialogue
        assert tuple(row[3:] for row in dialogue) == expected, dialogue
        assert [row[2] for row in dialogue] == sorted({row[2] for row in dialogue}), dialogue
        assert requests == [expected[:2 * i + 1] for i in range(len(TURNS))], requests


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_ask_log_resume.py /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: resumed ask appends usage once and distinguishes measured zero from missing counts")
