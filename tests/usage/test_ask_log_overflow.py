#!/usr/bin/env python3
"""A resumed ask exceeding v87's signed token range must roll back its save.

Usage: python3 -B tests/usage/test_ask_log_overflow.py /absolute/path/to/blood-term-llm
"""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading


MODEL = "fixture-local"
LIMIT = (1 << 63) - 1
PRIOR = (LIMIT - 10, LIMIT - 4)
TOOL_ROUND = (3, 1)
SEED_QUESTION = "First question"
SEED_ANSWER = "First answer"
QUESTION = "Resume and read the fixture note once"
ANSWER = "Resumed answer"
NOTE = "Synthetic fixture note"
CALL_ID = "call_overflow"
WARNING = "warning: session could not be saved"


def sse(delta, reason, counts):
    def frame(choices, **extra):
        event = {"id": "overflow", "object": "chat.completion.chunk",
                 "model": MODEL, "choices": choices, **extra}
        return f"data: {json.dumps(event)}\n\n"

    usage = {"prompt_tokens": counts[0], "completion_tokens": counts[1]}
    return (frame([{"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None}])
            + frame([{"index": 0, "delta": {}, "finish_reason": reason}])
            + frame([], usage=usage) + "data: [DONE]\n\n").encode("ascii")


def snapshot(path):
    # No writes, generated fixtures, or native packets are used to seed the totals.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT version FROM schema_version").fetchall() == [(87,)]
        sessions = db.execute(
            "SELECT id, number, mode, input_tokens, output_tokens,"
            " typeof(input_tokens), typeof(output_tokens), user_turns, llm_turns,"
            " transcript_rev, updated_at FROM sessions ORDER BY id"
        ).fetchall()
        messages = db.execute(
            "SELECT * FROM messages ORDER BY session_id, sequence, id"
        ).fetchall()
        receipts = db.execute(
            "SELECT key, value FROM metadata WHERE key GLOB 'blood.tools.*' ORDER BY key"
        ).fetchall()
    return sessions, messages, receipts


def answer_events(proc, text, counts, calls, tools, last_tokens):
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    assert "".join(e["text"] for e in events if e["type"] == "text.delta") == text, events
    stats, done = events[-2:]
    assert (stats["type"], done["type"]) == ("stats", "done"), events
    assert (stats["input_tokens"], stats["output_tokens"]) == counts, stats
    assert (stats["llm_calls"], stats["tool_calls"]) == (calls, tools), stats
    assert done["tokens"] == last_tokens, done


def check(binary, root, final_round, overflow):
    root.mkdir()
    db = root / "sessions.db"
    (root / "note.txt").write_text(NOTE + "\n", encoding="utf-8")
    call = {"index": 0, "id": CALL_ID, "type": "function",
            "function": {"name": "read_file", "arguments": '{"path":"note.txt"}'}}
    responses = [sse({"content": SEED_ANSWER}, "stop", PRIOR),
                 sse({"tool_calls": [call]}, "tool_calls", TOOL_ROUND),
                 sse({"content": ANSWER}, "stop", final_round)]
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def log_message(self, *_):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1 << 20:
                self.send_error(400)
                return
            data = json.loads(self.rfile.read(length))
            if self.path != "/v1/chat/completions" or len(requests) >= len(responses):
                self.send_error(404)
                return
            reply = responses[len(requests)]
            requests.append(data)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    env = {"PATH": "/usr/bin:/bin", "TERM": "dumb", "LC_ALL": "C.UTF-8",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for name, directory in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                            ("XDG_CACHE_HOME", "cache"), ("XDG_DATA_HOME", "data"),
                            ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run"),
                            ("TMPDIR", "tmp")):
        path = root / directory
        path.mkdir(mode=0o700)
        env[name] = str(path)

    def run(*args):
        return subprocess.run([str(binary), *args], env=env, cwd=root,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=12)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        host = f"http://127.0.0.1:{server.server_port}"
        env["OLLAMA_HOST"] = host
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        config.mkdir()
        (config / "config.yaml").write_text(
            f"default_provider: ollama\nproviders:\n  ollama:\n    model: {MODEL}\n    base_url: {host}\n",
            encoding="utf-8",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            init = run("db", "init", "sessions", str(db))
            assert init.returncode == 0, (init.stdout, init.stderr)
            ask = ("ask", "--session-db", str(db), "--json", "--no-search",
                   "--timeout", "5s", "-p", f"ollama:{MODEL}")
            seed = run(*ask, "--tools", "none", SEED_QUESTION)
            answer_events(seed, SEED_ANSWER, PRIOR, calls=1, tools=0, last_tokens=PRIOR[1])
            assert WARNING not in seed.stderr, seed.stderr
            before = snapshot(db)
            sessions, messages, receipts = before
            (row,) = sessions
            session_id = row[0]
            assert row[1:7] == (1, "ask", *PRIOR, "integer", "integer"), row
            assert len(messages) == 2 and not receipts, (messages, receipts)

            resumed = run(*ask, f"--resume={session_id}", "--tools", "read_file", QUESTION)
        finally:
            server.shutdown()
            thread.join()

    delta = tuple(a + b for a, b in zip(TOOL_ROUND, final_round))
    answer_events(resumed, ANSWER, delta, calls=2, tools=1, last_tokens=final_round[1])
    assert len(requests) == 3, requests
    assert [(m["role"], m["content"]) for m in requests[1]["messages"]
            if m["role"] in ("user", "assistant")] == [
                ("user", SEED_QUESTION), ("assistant", SEED_ANSWER), ("user", QUESTION)
            ], requests[1]
    (tool_result,) = [m for m in requests[2]["messages"] if m["role"] == "tool"]
    assert tool_result["tool_call_id"] == CALL_ID and NOTE in tool_result["content"], tool_result

    after = snapshot(db)
    if overflow:
        assert resumed.stderr.splitlines().count(WARNING) == 1, resumed.stderr
        assert after == before, (before, after)
    else:
        # The identical resumed tool exchange must save when both sums fit exactly.
        assert WARNING not in resumed.stderr, resumed.stderr
        sessions, messages, receipts = after
        (row,) = sessions
        assert row[:7] == (session_id, 1, "ask", LIMIT, LIMIT, "integer", "integer"), row
        assert len(messages) == 4 and messages[:2] == before[1], messages
        ((receipt, tools),) = receipts
        assert receipt == f"blood.tools.{session_id}.2" and json.loads(tools) == ["read_file"], receipts


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    with TemporaryDirectory(prefix="blood-overflow-") as directory:
        binary, root = Path(sys.argv[1]), Path(directory)
        check(binary, root / "fits", (7, 3), overflow=False)
        check(binary, root / "input", (8, 3), overflow=True)
        check(binary, root / "output", (7, 4), overflow=True)
    print("OK: signed usage overflow leaves v87 session, transcript, and receipts unchanged")
