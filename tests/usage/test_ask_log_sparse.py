#!/usr/bin/env python3
"""Check sparse Chat Completions usage: python3 -B tests/usage/test_ask_log_sparse.py /abs/term-llm."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


PARTS = ("The test fixture ", "returned a real streamed answer.")
CASES = (
    ("absent", [], None),
    ("null", [None], None),
    ("empty", [{}], None),
    ("no_directional_counts", [{"prompt_tokens": None, "total_tokens": 40}], None),
    ("input_only", [{"prompt_tokens": 17}], (17, 0)),
    ("output_only", [{"prompt_tokens": None, "completion_tokens": 7}], (0, 7)),
    ("measured_zero", [{"completion_tokens": 0}], (0, 0)),
    ("replace_with_zero", [{"prompt_tokens": 19, "completion_tokens": 8},
                           {"prompt_tokens": 0}], (0, 8)),
    ("replace_present_fields", [
        {"prompt_tokens": 19, "completion_tokens": 8},
        {"prompt_tokens": 19, "completion_tokens": 8},
        {"prompt_tokens": 11, "completion_tokens": None},
        {"completion_tokens": 3},
        None,
        {},
    ], (11, 3)),
)


def fixture_reply(snapshots):
    def chunk(choices, **fields):
        return dict(id="fixture-turn", object="chat.completion.chunk",
                    model="fixture", choices=choices, **fields)

    events = [chunk([{"index": 0, "delta": {"content": part}, "finish_reason": None}])
              for part in PARTS]
    events.append(chunk([{"index": 0, "delta": {}, "finish_reason": "stop"}]))
    events.extend(chunk([], usage=snapshot) for snapshot in snapshots)
    return ("".join(f"data: {json.dumps(event)}\n\n" for event in events)
            + "data: [DONE]\n\n").encode("utf-8")


def check_rows(stdout, expected):
    rows = [json.loads(line) for line in stdout.splitlines()]
    assert rows and rows[0]["type"] == "session.started", rows
    assert not any(row["type"] == "error" for row in rows), rows
    seq = [row["seq"] for row in rows]
    assert all(type(n) is int for n in seq), seq
    assert seq == list(range(seq[0], seq[0] + len(seq))), seq

    text = "".join(row["text"] for row in rows if row["type"] == "text.delta")
    assert text == "".join(PARTS), text
    usage = [row for row in rows if row["type"] == "usage"]
    assert len(usage) == int(expected is not None), rows
    stats = [row for row in rows if row["type"] == "stats"]
    done = [row for row in rows if row["type"] == "done"]
    assert len(stats) == len(done) == 1 and rows[-2:] == [stats[0], done[0]], rows

    def check_counts(row, counts):
        for field, count in zip(("input_tokens", "output_tokens"), counts):
            assert type(row[field]) is int and row[field] == count, row

    if expected is not None:
        event = usage[0]
        assert event["seq"] < stats[0]["seq"], rows
        assert isinstance(event["ts"], str) and event["ts"], event
        check_counts(event, expected)

    counts = expected if expected is not None else (0, 0)
    check_counts(stats[0], counts)
    for field, value in (("llm_calls", 1), ("tool_calls", 0)):
        assert type(stats[0][field]) is int and stats[0][field] == value, stats[0]
    assert type(done[0]["tokens"]) is int and done[0]["tokens"] == counts[1], done[0]


def check(binary, label, snapshots, expected):
    payload = fixture_reply(snapshots)
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            if self.path != "/v1/chat/completions" or body.get("stream") is not True:
                self.send_error(400, "expected streaming Chat Completions")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with TemporaryDirectory(prefix=f"a43-{label}-") as tmp:
        root = Path(tmp)
        env = {"HOME": tmp, "PATH": "/usr/bin:/bin", "TERM": "dumb", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "TMPDIR"):
            directory = root / key.lower()
            directory.mkdir()
            env[key] = str(directory)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()
        db = root / "unused.db"
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            config.write_text(
                "default_provider: fixture-local\n"
                "providers:\n"
                "  fixture-local:\n"
                "    type: openai_compatible\n"
                f"    base_url: http://127.0.0.1:{server.server_port}/v1\n"
                "    api_key: fake-local-fixture-key\n"
                "    model: fixture\n",
                encoding="utf-8",
            )
            thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    [str(binary), "ask", "--no-session", "--session-db", str(db),
                     "--tools", "none", "--json", "-p", "fixture-local:fixture", "fixture question"],
                    env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                    encoding="utf-8", timeout=12,
                )
            finally:
                server.shutdown()
                thread.join()
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert len(requests) == 1, requests
        assert requests[0][0] == "/v1/chat/completions", requests
        assert requests[0][1]["model"] == "fixture", requests
        assert not list(root.glob("unused.db*")), "--no-session created database files"
        check_rows(result.stdout, expected)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    cli = Path(sys.argv[1]).resolve(strict=True)
    for case in CASES:
        try:
            check(cli, *case)
        except AssertionError as error:
            raise AssertionError(f"{case[0]}: {error}") from error
    print("OK: absent and sparse usage, per-field snapshot replacement, and contiguous JSONL")
