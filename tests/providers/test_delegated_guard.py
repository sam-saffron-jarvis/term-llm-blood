#!/usr/bin/env python3
"""SDK-free delegated OpenRouter ask with a separate direct Guardian reviewer."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread


PROVIDER = "openrouter"
MODEL = "fixture/main"
JUDGE = "fixture-judge"
TOKEN = "synthetic-fixture-token-1234"
JUDGE_KEY = "synthetic-guardian-key"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/openrouter/"
CHAT = MOUNT + "chat/completions"
REVIEW = "/review/v1/chat/completions"
TOOL_ID = "call_fixture"
ARGS = {"command": "printf x >> count.txt"}
PROMPT = "Append x once to the local count.txt file using the shell."
FINISHED = "Synthetic Guardian turn finished."
RATIONALE = "synthetic review rationale, not for foreground"


def sse(delta, reason):
    def packet(choices):
        return b"data: " + json.dumps({"choices": choices}).encode() + b"\n\n"

    return (packet([dict(index=0, delta=delta, finish_reason=None)])
            + packet([dict(index=0, delta={}, finish_reason=reason)])
            + b"data: [DONE]\n\n")


@contextmanager
def serve(label, requests, responses, target):
    class Peer(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_args):
            pass

        def handle_request(self):
            body = None
            if self.command == "POST":
                try:
                    size = int(self.headers["Content-Length"] or "0")
                    if not 0 < size <= 1024 * 1024:
                        raise ValueError("invalid request size")
                    body = json.loads(self.rfile.read(size))
                except ValueError:
                    self.send_error(400)
                    return
            route = (label, self.command, self.path)
            requests.append((route, self.headers.get("Authorization"), body, target.exists()))
            queue = responses.get((self.command, self.path))
            if not queue:
                self.send_error(404)
                return
            mime, payload = queue.pop(0)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = handle_request

    with HTTPServer(("127.0.0.1", 0), Peer) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def section(text, name):
    _, start, rest = text.partition(f">>> {name} START\n")
    body, end, _ = rest.partition(f"\n>>> {name} END\n")
    assert start and end, f"missing Guardian {name} section"
    return body


def check(binary, allow):
    discovery = {"revision": 1, "providers": [{
        "id": PROVIDER, "family": "inference", "routes": [{
            "name": PROVIDER, "profile": PROVIDER, "local_prefix": MOUNT, "websocket": False,
        }],
    }]}
    verdict = json.dumps(dict(outcome="allow" if allow else "deny",
                              risk_level="low" if allow else "high",
                              user_authorization="high" if allow else "unknown",
                              rationale=RATIONALE))
    event = dict(index=0, id=TOOL_ID, type="function",
                 function=dict(name="shell", arguments=json.dumps(ARGS)))
    requests = []
    proxy_responses = {
        ("GET", DISCOVERY): [("application/json", json.dumps(discovery).encode())] * 2,
        ("POST", CHAT): [
            ("text/event-stream", sse(dict(tool_calls=[event]), "tool_calls")),
            ("text/event-stream", sse(dict(content=FINISHED), "stop")),
        ],
    }
    judge_responses = {("POST", REVIEW): [("text/event-stream", sse(dict(content=verdict), "stop"))]}

    with tempfile.TemporaryDirectory(prefix="guard-") as directory:
        root = Path(directory).resolve()
        home, bin_dir, work = (root / name for name in ("home", "bin", "work"))
        config_dir = home / ".config" / "term-llm"
        config_dir.mkdir(parents=True)
        bin_dir.mkdir()
        work.mkdir()
        exe = bin_dir / "term-llm"
        shutil.copyfile(binary, exe)
        exe.chmod(0o700)
        target = work / "count.txt"
        env = dict(HOME=str(home), PATH=str(bin_dir), XDG_CONFIG_HOME=str(config_dir.parent),
                   LC_ALL="C.UTF-8", TERM="dumb", TERM_LLM_SKIP_UPDATE_CHECK="1")

        with (serve("proxy", requests, proxy_responses, target) as proxy,
              serve("review", requests, judge_responses, target) as review):
            config = config_dir / "config.yaml"
            config.write_text(f"""default_provider: {PROVIDER}
providers:
  {PROVIDER}:
    model: {MODEL}
    base_url: {proxy}/must-not-use/v1
    api_key: synthetic-foreground-direct-key
  ollama:
    type: openai_compatible
    model: {JUDGE}
    base_url: {review}/review/v1
    api_key: {JUDGE_KEY}
proxy:
  url: {proxy}
  token: {TOKEN}
  providers: [{PROVIDER}]
guardian:
  provider: ollama
  model: {JUDGE}
  timeout_seconds: 5
""", encoding="utf-8")
            config.chmod(0o600)
            result = subprocess.run(
                [str(exe), "ask", "--no-session", "--porcelain", "--no-spinner", "--no-search",
                 "--tools", "shell", "--approval", "auto", PROMPT],
                cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=20,
            )

        routes = [entry[0] for entry in requests]
        assert result.returncode == 0 and result.stdout.strip() == FINISHED, (
            f"{'allow' if allow else 'deny'} ask failed (exit {result.returncode}, routes: {routes})"
        )
        assert [route for route in routes if route[1] == "POST"] == [
            ("proxy", "POST", CHAT), ("review", "POST", REVIEW), ("proxy", "POST", CHAT),
        ], routes
        assert routes[0] == ("proxy", "GET", DISCOVERY), routes
        for (role, method, path), auth, _, _ in requests:
            assert method == "POST" or (role, method, path) == ("proxy", "GET", DISCOVERY), routes
            expected_key = TOKEN if role == "proxy" else JUDGE_KEY
            assert auth == f"Bearer {expected_key}", f"wrong authentication on {role} route"

        (_, _, first, _), (_, _, judge, already_ran), (_, _, follow, _) = [
            entry for entry in requests if entry[0][1] == "POST"
        ]
        assert not already_ran, "tool executed before Guardian answered"
        assert judge["model"] == JUDGE and judge["stream"] is True and not judge.get("tools")
        evidence, = [message["content"] for message in judge["messages"] if message["role"] == "user"]
        transcript = section(evidence, "TRANSCRIPT")
        assert any(entry.get("role") == "user" and entry.get("text") == PROMPT
                   for entry in (json.loads(line) for line in transcript.splitlines() if line.startswith("{")))
        proposal = section(evidence, "APPROVAL REQUEST")
        assert json.loads(proposal[proposal.index("{"):]) == {
            "type": "shell", "command": ARGS["command"], "workdir": str(work),
        }, "Guardian did not receive the exact local action"
        assert first["model"] == follow["model"] == MODEL
        assert any(tool["function"]["name"] == "shell" for tool in first["tools"])
        assert first["tools"] == follow["tools"]
        assert "APPROVAL REQUEST START" not in json.dumps(follow)
        receipt, = [message for message in follow["messages"] if message["role"] == "tool"]
        assert receipt["tool_call_id"] == TOOL_ID
        assert RATIONALE not in json.dumps([m for m in follow["messages"] if m is not receipt])
        content = receipt["content"]
        assert "interactive approval required" not in content.lower()
        if allow:
            assert RATIONALE not in content and "denied" not in content.lower()
            assert target.read_bytes() == b"x"
        else:
            assert content.startswith(f"Error [PERMISSION_DENIED]: guardian denied this action: {RATIONALE}. ")
            assert not target.exists()


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    for allow in (True, False):
        check(binary, allow)
    print("OK: SDK-free OpenRouter foreground, isolated Guardian review, exact allow once and deny never")


if __name__ == "__main__":
    main()
