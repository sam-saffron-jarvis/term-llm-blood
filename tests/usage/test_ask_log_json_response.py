#!/usr/bin/env python3
"""Check ask usage for a complete HTTP JSON response, not an SSE stream.

Run with python3 -B tests/usage/test_ask_log_json_response.py /absolute/path/to/term-llm.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


MODEL = "fixture-local"
ANSWER = "A complete JSON reply."
INPUT, OUTPUT = 23, 9


def check(binary, measured):
    reply = {
        "id": "chatcmpl-json-fixture",
        "object": "chat.completion",
        "created": 1,
        "model": MODEL,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": ANSWER},
            "finish_reason": "stop",
        }],
    }
    if measured:
        reply["usage"] = {
            "prompt_tokens": INPUT,
            "completion_tokens": OUTPUT,
            "total_tokens": INPUT + OUTPUT,
            "unrecognized_detail": {"marker": "synthetic provider-only payload"},
        }
    payload = json.dumps(reply).encode("utf-8")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body.get("model"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with tempfile.TemporaryDirectory(prefix="json-response-") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(tmp)
        host = f"http://127.0.0.1:{server.server_port}"
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(root),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "TMPDIR": str(root / "tmp"),
            "OLLAMA_HOST": host,
            "TERM": "dumb",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        config.mkdir(parents=True)
        Path(env["TMPDIR"]).mkdir()
        (config / "config.yaml").write_text(
            "default_provider: ollama\nproviders:\n  ollama:\n"
            f"    type: ollama\n    model: {MODEL}\n    base_url: {host}/v1\n",
            encoding="utf-8",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [str(binary), "ask", "--no-session", "--tools", "none", "--json",
                 "-p", f"ollama:{MODEL}", "Give a fixture answer."],
                env=env, cwd=root, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", timeout=10,
            )
        finally:
            server.shutdown()
            thread.join()

    assert result.returncode == 0, (measured, result.stdout, result.stderr)
    assert requests == [MODEL], requests
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    kinds = [row["type"] for row in rows]
    assert "error" not in kinds, rows
    assert "".join(row["text"] for row in rows if row["type"] == "text.delta") == ANSWER, rows
    assert kinds[-2:] == ["stats", "done"] and kinds.count("stats") == 1, rows
    expected = (INPUT, OUTPUT) if measured else (0, 0)
    stats, done = rows[-2:]
    check_counts(stats, expected)
    assert stats["llm_calls"] == 1 and stats["tool_calls"] == 0, stats
    assert done["tokens"] == expected[1], done
    assert kinds.count("usage") == int(measured), (measured, rows)
    if measured:
        usage_at = kinds.index("usage")
        assert usage_at < len(rows) - 2, rows
        usage = rows[usage_at]
        assert set(usage) == {"type", "seq", "ts", "input_tokens", "output_tokens",
                              "cached_input_tokens", "cache_write_tokens"}, usage
        assert usage["cached_input_tokens"] == usage["cache_write_tokens"] == 0, usage
        check_counts(usage, expected)


def check_counts(row, expected):
    actual = row["input_tokens"], row["output_tokens"]
    assert all(type(count) is int for count in actual) and actual == expected, row


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    cli = Path(sys.argv[1]).resolve(strict=True)
    check(cli, measured=True)
    check(cli, measured=False)
    print("OK: ask accounts for complete JSON replies only when usage is present")
