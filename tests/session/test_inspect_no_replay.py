"""A Go v87 pending call is display-only, including under explicit ask resume."""

import json
import select
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

from session_inspect_fixture import DIALOGUE, IDS, TOOL_NAMES, seed


REPLY = "A42 synthetic provider reached"
MODEL = "fixture"
PROVIDER = "a42-local"


def check(binary):
    assert binary.is_absolute(), "expected an absolute Blood executable path"
    requests = []

    class Peer(BaseHTTPRequestHandler):
        timeout = 2

        def log_message(self, *_):
            pass

        def do_POST(self):
            requests.append(self.path)
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 16 * 1024 or len(self.rfile.read(size)) != size:
                self.send_error(400)
                return
            data = {"id": "a42", "model": MODEL, "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": REPLY},
                 "finish_reason": None},
            ]}
            stop = {"id": "a42", "choices": [
                {"index": 0, "delta": {}, "finish_reason": "stop"},
            ]}
            body = f"data: {json.dumps(data)}\n\ndata: {json.dumps(stop)}\n\ndata: [DONE]\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with tempfile.TemporaryDirectory(prefix="blood-a42-no-replay-") as tmp, \
            HTTPServer(("127.0.0.1", 0), Peer) as peer:
        root = Path(tmp).resolve()
        origin = f"http://127.0.0.1:{peer.server_port}"
        env = {"TERM": "dumb", "NO_COLOR": "1", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1", "NO_PROXY": "127.0.0.1",
               "no_proxy": "127.0.0.1"}
        # Sink proxy-aware unexpected routes locally; inherit no ambient config or keys.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        for key, dirname in (("HOME", "home"), ("TMPDIR", "tmp"), ("PATH", "bin"),
                             ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
                             ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                             ("XDG_RUNTIME_DIR", "runtime")):
            folder = root / dirname
            folder.mkdir(mode=0o700)
            env[key] = str(folder)
        config_dir = root / "config" / "term-llm"
        config_dir.mkdir(mode=0o700)
        config = config_dir / "config.yaml"
        config.write_text(f"""default_provider: {PROVIDER}
providers:
  {PROVIDER}:
    type: openai_compatible
    base_url: {origin}/v1
    model: {MODEL}
    api_key: synthetic-a42-key
""", encoding="utf-8")
        env["TERM_LLM_CONFIG"] = str(config)
        db = seed(root)
        original = db.read_bytes()
        original_paths = set(root.rglob("*"))

        def run(*args):
            return subprocess.run([str(binary), *args], cwd=root, env=env,
                                  input=b"", capture_output=True, timeout=8, check=False)

        def unchanged(label):
            # Before the positive control nobody accepts connections. A TCP
            # connect, even without a valid HTTP request, queues on the listener.
            assert not select.select([peer], [], [], 0)[0], (label, "provider contact")
            assert db.read_bytes() == original, (label, "imported database changed")
            assert set(root.rglob("*")) == original_paths, (label, "filesystem side effect")

        shown = run("sessions", "--session-db", str(db), "show", "--json", "#3")
        unchanged("show")
        assert shown.returncode == 0, ("pending transcript not inspectable", shown.stderr)
        detail = json.loads(shown.stdout)
        assert (detail["session"]["number"], detail["session"]["id"]) == (3, IDS[3])
        messages = detail["messages"]
        assert tuple(message["text_content"] for message in messages
                     if message["role"] in ("user", "assistant") and message["text_content"]) == DIALOGUE[3]
        summaries = [summary for message in messages if message["role"] == "assistant"
                     for summary in message.get("tool_summaries", [])]
        assert any(TOOL_NAMES[3] in summary for summary in summaries), "pending assistant call not displayed"
        assert not any(message["role"] == "tool" for message in messages), "invented tool result"

        ask = ("ask", "--text", "--no-spinner", "--no-search", "--tools", "none",
               "--timeout", "3s")
        for selector in ("#3", IDS[3]):
            denied = run(*ask, "--session-db", str(db), f"--resume={selector}",
                         "Continue the synthetic conversation.")
            unchanged(selector)
            assert denied.returncode > 0 and denied.stdout == b"", selector
            assert b"session not found" in denied.stderr.lower(), (selector, denied.stderr)

        # Show the same config and ask flags can actually reach this peer when
        # not resuming. The synthetic provider cannot issue tool calls.
        worker = Thread(target=peer.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            control = run(*ask, "--no-session", "Synthetic connection control.")
        finally:
            peer.shutdown()
            worker.join()
        assert control.returncode == 0 and REPLY.encode() in control.stdout, control.stderr
        assert requests == ["/v1/chat/completions"], requests


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_inspect_no_replay.py /absolute/path/to/blood-term-llm")
    check(Path(sys.argv[1]))
    print("OK: pending Go transcript is inspectable but cannot be resumed by ask")
