#!/usr/bin/env python3
"""Exercise loop's max boundary against a private Ollama fixture."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread


MODEL = "fixture"
MARKER = "COMPLETE"
PENDING = "still pending\n"
PROMPT = "Return a fixture-only reply."
REPLIES = ("fixture-max-reply-one", "fixture-max-reply-two")


def check(binary):
    requests = []
    unexpected = []
    finish_at_limit = False
    private_partial = "synthetic-partial-response"
    private_error = "synthetic-provider-error"

    class Handler(BaseHTTPRequestHandler):
        timeout = 4

        def parse_request(self):
            if not super().parse_request():
                return False
            if self.command not in ("GET", "POST"):
                unexpected.append((self.command, self.path))
            return True

        def log_message(self, _format, *_args):
            pass

        def reply(self, kind, payload):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def reply_json(self, value):
            self.reply("application/json", json.dumps(value).encode())

        def do_GET(self):
            if self.path == "/api/tags":
                self.reply_json({"models": [{"name": MODEL, "model": MODEL}]})
            else:
                unexpected.append(("GET", self.path))
                self.send_error(404)

        def do_POST(self):
            size = int(self.headers['Content-Length'])
            assert 0 < size <= 32 * 1024, size
            body = json.loads(self.rfile.read(size))
            if self.path == "/api/show":
                self.reply_json({"capabilities": ["completion"]})
                return
            if self.path not in {"/api/chat", "/v1/chat/completions"}:
                unexpected.append(("POST", self.path))
                self.send_error(404)
                return

            index = len(requests)
            requests.append(body)
            if index >= len(REPLIES):
                self.send_error(400, "request exceeded fixture max")
                return
            if finish_at_limit and index == 0:
                partial = {'choices': [{'index': 0, 'delta': {'content': private_partial},
                                       'finish_reason': None}]}
                error = {'error': {'message': private_error}}
                wire = f'data: {json.dumps(partial)}\n\ndata: {json.dumps(error)}\n\n'
                self.reply('text/event-stream', wire.encode())
                return
            if finish_at_limit:
                done.write_text(MARKER + '\n', encoding='utf-8')
            text = REPLIES[index]
            if self.path == "/api/chat":
                packets = [
                    {"model": MODEL, "message": {"role": "assistant", "content": text}, "done": False},
                    {"model": MODEL, "message": {"role": "assistant", "content": ""},
                     "done": True, "done_reason": "stop", "prompt_eval_count": 1, "eval_count": 1},
                ]
                wire = "".join(json.dumps(packet) + "\n" for packet in packets)
                self.reply("application/x-ndjson", wire.encode())
            else:
                packets = [
                    {"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None},
                    {"index": 0, "delta": {}, "finish_reason": "stop"},
                ]
                wire = "".join(f"data: {json.dumps({'choices': [packet]})}\n\n" for packet in packets)
                self.reply("text/event-stream", (wire + "data: [DONE]\n\n").encode())

    with tempfile.TemporaryDirectory(prefix="term-llm-a48-max-") as temp:
        root = Path(temp)
        env = {
            "PATH": str(root / "empty-bin"),
            "TERM": "dumb",
            "LC_ALL": "C.UTF-8",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key, name in {
            "HOME": "home",
            "XDG_CONFIG_HOME": "config",
            "XDG_DATA_HOME": "data",
            "XDG_CACHE_HOME": "cache",
            "XDG_STATE_HOME": "state",
            "XDG_RUNTIME_DIR": "runtime",
            "TMPDIR": "tmp",
        }.items():
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        cwd = root / "work"
        cwd.mkdir()
        done = cwd / "done.txt"
        done.write_text(PENDING, encoding="utf-8")
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            config.write_text(
                "default_provider: ollama\n"
                "providers:\n"
                "  ollama:\n"
                "    type: ollama\n"
                f"    model: {MODEL}\n"
                f"    base_url: http://127.0.0.1:{server.server_port}\n"
                "tools:\n"
                "  enabled: []\n"
                "sessions:\n"
                "  enabled: true\n",
                encoding="utf-8",
            )
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            def invoke(*extra):
                return subprocess.run(
                    [binary, "loop", "-p", f"ollama:{MODEL}", "--no-session", "--no-search",
                     "--max=2", "--done-file", f"done.txt:{MARKER}", *extra, PROMPT],
                    cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    text=True, timeout=15,
                )

            try:
                run = invoke()
                assert done.read_text(encoding="utf-8") == PENDING, "predicate file changed"
                max_requests = requests.copy()
                requests.clear()
                finish_at_limit = True
                recovered = invoke('--history=1')
            finally:
                server.shutdown()
                thread.join()

        assert run.returncode == 0, (run.returncode, run.stderr)
        assert not unexpected, unexpected
        assert len(max_requests) == 2, f"expected exactly two inference requests, got {len(max_requests)}"
        for body in max_requests:
            assert body.get("model") == MODEL and body.get("stream") is True, body
            assert not body.get("tools"), body
        assert all(run.stdout.count(reply) == 1 for reply in REPLIES), run.stdout
        assert run.stdout.index(REPLIES[0]) < run.stdout.index(REPLIES[1]), run.stdout
        assert run.stderr.splitlines().count("[loop] Max iterations (2) reached") == 1, run.stderr
        assert "[loop] Done condition met" not in run.stderr, run.stderr
        assert "[loop] Iteration 3" not in run.stderr, run.stderr
        assert recovered.returncode == 0, (recovered.returncode, recovered.stderr)
        assert len(requests) == 2, requests
        assert recovered.stdout.splitlines() == [REPLIES[1]], recovered.stdout
        assert '[loop] Done condition met after 2 iterations' in recovered.stderr, recovered.stderr
        assert '[loop] Max iterations' not in recovered.stderr, recovered.stderr
        assert 'FAILED: provider request failed' in requests[1]['messages'][-1]['content'], requests[1]
        visible = recovered.stdout + recovered.stderr + json.dumps(requests[1])
        assert private_partial not in visible and private_error not in visible, visible
        assert not list(root.rglob("sessions.db*")), "--no-session created a session DB or sidecars"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("A48 max boundary: OK")
