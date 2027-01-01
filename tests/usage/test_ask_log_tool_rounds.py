#!/usr/bin/env python3
"""Run with python3 -B tests/usage/test_ask_log_tool_rounds.py /absolute/path/to/term-llm."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from test_ask_log_journey import seed


NAME = "sample.txt"
NOTE = "synthetic authorized note"
ANSWER = "Fixture read complete."
QUESTION = "Read the local sample."
CALL = {"index": 0, "id": "call_sample", "type": "function", "function": {
    "name": "read_file", "arguments": json.dumps({"path": NAME}),
}}


def sse(events, done=True):
    return ("".join(f"data: {json.dumps(e)}\n\n" for e in events)
            + ("data: [DONE]\n\n" if done else "")).encode()


def choice(delta, finish):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def counts(input_count, output_count):
    return {"choices": [], "usage": {"prompt_tokens": input_count,
                                   "completion_tokens": output_count}}


def run(cli, fail):
    calls = []

    class Fixture(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/chat/completions" or not 0 < size <= 65536 or len(calls) >= 2:
                self.send_error(400)
                return
            calls.append(json.loads(self.rfile.read(size)))
            if len(calls) == 1:
                payload = sse([choice({"tool_calls": [CALL]}, "tool_calls"),
                               counts(19, 6), counts(19, 6)])
            else:
                payload = sse([choice({"content": ANSWER}, "stop"), counts(23, 9)], done=not fail)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with TemporaryDirectory(prefix="tool-rounds-") as tmp:
        root = Path(tmp)
        db = root / "sessions.db"
        seed(db)
        (root / NAME).write_text(NOTE, encoding="utf-8")
        env = {key: str(root / key) for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
               "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "PATH")}
        for path in env.values():
            Path(path).mkdir(mode=0o700)
        env.update(TERM="dumb", LC_ALL="C.UTF-8", TERM_LLM_SKIP_UPDATE_CHECK="1")
        cfg = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        cfg.parent.mkdir(mode=0o700)
        with HTTPServer(("127.0.0.1", 0), Fixture) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            env.update(OLLAMA_HOST=base, HTTP_PROXY=base, HTTPS_PROXY=base,
                       ALL_PROXY=base, NO_PROXY="127.0.0.1")
            cfg.write_text("default_provider: ollama\nskills:\n  enabled: false\n"
                           f"providers:\n  ollama:\n    model: fixture\n    base_url: {base}\n",
                           encoding="utf-8")
            worker = Thread(target=server.serve_forever, args=(0.05,))
            worker.start()
            try:
                result = subprocess.run(
                    [str(cli), "ask", "-p", "ollama:fixture", "--json", "--tools", "read_file", "--yolo",
                     "--max-turns", "3", "--session-db", str(db), QUESTION],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=12,
                )
            finally:
                server.shutdown()
                worker.join()

        assert (result.returncode > 0 if fail else result.returncode == 0), result
        initial, next_call = calls
        tool, = initial["tools"]
        assert tool["function"]["name"] == "read_file", initial
        assert next_call["messages"][:-2] == initial["messages"], next_call
        receipt = next_call["messages"][-1]
        assert (receipt["role"], receipt["tool_call_id"], receipt["content"]) == (
            "tool", CALL["id"], f"1: {NOTE}"), receipt
        assert NOTE not in result.stdout + result.stderr

        events = [json.loads(line) for line in result.stdout.splitlines()]
        kinds = [e["type"] for e in events]
        assert [e["seq"] for e in events] == list(range(len(events))), events
        assert [kind for kind in kinds if kind != "text.delta"] == [
            "session.started", "tool.started", "usage", "tool.completed",
            "error" if fail else "usage", "stats", "done",
        ], events
        usage = [(e["input_tokens"], e["output_tokens"]) for e in events if e["type"] == "usage"]
        assert usage == ([(19, 6)] if fail else [(19, 6), (23, 9)]), events
        stats, done = events[-2:]
        totals = (19, 6) if fail else (42, 15)
        assert (stats["input_tokens"], stats["output_tokens"]) == totals, stats
        assert (stats["llm_calls"], stats["tool_calls"], done["tokens"]) == (1 if fail else 2, 1, 0 if fail else 9), events
        if not fail:
            assert "".join(e["text"] for e in events if e["type"] == "text.delta") == ANSWER, events
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            saved = conn.execute("SELECT mode,input_tokens,output_tokens FROM main.sessions").fetchall()
            assert saved == ([] if fail else [("ask", *totals)]), (saved, result.stderr)
            if fail:
                assert conn.execute("SELECT count(*) FROM main.messages").fetchone() == (0,)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    for fail in (False, True):
        run(Path(sys.argv[1]), fail)
    print("OK: measured tool rounds aggregate once; a later failed call is not saved")
