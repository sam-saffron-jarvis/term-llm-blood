#!/usr/bin/env python3
"""Single-file edit dry-run through a custom OpenAI-compatible endpoint.

Run with: python3 -B tests/providers/test_custom_edit.py /absolute/path/to/term-llm

A temporary openai_compatible provider points at a synthetic loopback SSE
fixture. The edit command must send the exact configured model, accept the
streamed proposal, print only the dry-run diff, leave the target untouched,
make exactly one provider request, and execute nothing.
"""

import http.server
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


PROVIDER = "lab"
MODEL = "fixture-edit-model"
API_KEY = "fixture-a11-edit-key"
TARGET = "edit-note.txt"
REQUEST = "Replace the draft status with reviewed."
BEFORE = "title: synthetic note\nstatus: draft\nowner: fixture\n"
PROPOSAL = (
    f"[FILE: {TARGET}]\n"
    "<<<<<<< SEARCH\n"
    "status: draft\n"
    "=======\n"
    "status: reviewed\n"
    ">>>>>>> REPLACE\n"
    "[/FILE]\n"
)
EXPECTED_DIFF = (
    f"--- {TARGET}\n"
    f"+++ {TARGET}\n"
    "@@ -1,3 +1,3 @@\n"
    " title: synthetic note\n"
    "-status: draft\n"
    "+status: reviewed\n"
    " owner: fixture\n"
)


def sse_bytes(model):
    split = len(PROPOSAL) // 2
    events = [
        {
            "id": "chatcmpl-a11-edit",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": PROPOSAL[:split]},
                "finish_reason": None,
            }],
        },
        {
            "id": "chatcmpl-a11-edit",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {"content": PROPOSAL[split:]},
                "finish_reason": None,
            }],
        },
        {
            "id": "chatcmpl-a11-edit",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }],
        },
    ]
    data = b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n"
        for event in events
    )
    return data + b"data: [DONE]\n\n"


def check(binary):
    with tempfile.TemporaryDirectory(prefix="a11-edit-") as temporary:
        root = Path(temporary).resolve()
        workspace = root / "workspace"
        home = root / "home"
        xdg = root / "xdg"
        temp_dir = root / "tmp"
        for directory in (workspace, home, xdg, temp_dir):
            directory.mkdir(mode=0o700)

        target = workspace / TARGET
        target.write_bytes(BEFORE.encode("utf-8"))
        before = target.stat()

        records = []
        lock = threading.Lock()

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = False
            allow_reuse_address = True

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 5

            def log_message(self, *_):
                pass

            def record(self):
                length = self.headers.get("Content-Length")
                body = b""
                if length is not None:
                    try:
                        count = int(length)
                    except ValueError:
                        count = 0
                    if count > 0:
                        body = self.rfile.read(count)
                with lock:
                    records.append({
                        "method": self.command,
                        "path": self.path,
                        "headers": {
                            name.lower(): value
                            for name, value in self.headers.items()
                        },
                        "body": body,
                    })

            def reply(self, status, payload, kind="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(payload)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True

            def unexpected(self):
                self.record()
                self.reply(405, b'{"error":"unexpected request"}')

            do_GET = do_PUT = do_DELETE = do_PATCH = unexpected
            do_HEAD = do_OPTIONS = do_TRACE = unexpected

            def do_POST(self):
                self.record()
                if self.path != "/v1/chat/completions":
                    self.reply(404, b'{"error":"unexpected path"}')
                    return
                if self.headers.get_all("Authorization") != [f"Bearer {API_KEY}"]:
                    self.reply(401, b'{"error":"unexpected authorization"}')
                    return
                kind = self.headers.get("Content-Type", "").lower()
                if not kind.startswith("application/json"):
                    self.reply(415, b'{"error":"unexpected content type"}')
                    return
                with lock:
                    posts = sum(1 for item in records if item["method"] == "POST")
                if posts != 1:
                    self.reply(409, b'{"error":"duplicate request"}')
                    return
                self.reply(200, sse_bytes(MODEL), "text/event-stream")

        server = Server(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            config = root / "fixture.yaml"
            config.write_text(
                f"default_provider: {PROVIDER}\n"
                "providers:\n"
                f"  {PROVIDER}:\n"
                "    type: openai_compatible\n"
                f"    model: {MODEL}\n"
                f"    base_url: http://127.0.0.1:{server.server_port}/v1\n"
                f"    api_key: {API_KEY}\n",
                encoding="utf-8",
            )
            config.chmod(0o600)
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(xdg),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
                "XDG_CACHE_HOME": str(root / "cache"),
                "TMPDIR": str(temp_dir),
                "LC_ALL": "C.UTF-8",
                "TERM": "xterm-256color",
                "NO_COLOR": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }
            result = subprocess.run(
                [
                    str(binary),
                    "--config",
                    str(config),
                    "edit",
                    "--dry-run",
                    "--no-session",
                    "-p",
                    f"{PROVIDER}:{MODEL}",
                    "-f",
                    TARGET,
                    REQUEST,
                ],
                cwd=workspace,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
            out, err = result.stdout, result.stderr

            assert len(records) == 1, records
            record = records[0]
            assert record["method"] == "POST", record
            assert record["path"] == "/v1/chat/completions", record
            headers = record["headers"]
            assert headers.get("host") == f"127.0.0.1:{server.server_port}", headers
            assert headers.get("authorization") == f"Bearer {API_KEY}", headers
            assert headers.get("content-type", "").lower().startswith("application/json"), headers

            body = json.loads(record["body"].decode("utf-8"))
            assert body.get("model") == MODEL, body
            assert body.get("stream") is True, body
            assert not body.get("tools"), body
            assert "tool_choice" not in body, body
            messages = body.get("messages", [])
            assert [message.get("role") for message in messages] == ["system", "user"], messages
            payload = json.loads(messages[1]["content"])
            assert payload.get("target") == TARGET, payload
            assert payload.get("snapshot") == BEFORE, payload
            assert payload.get("read_only_context") == "", payload
            assert payload.get("request") == REQUEST, payload

            assert result.returncode == 0, (result.returncode, out, err)
            assert out == EXPECTED_DIFF.encode("utf-8"), out
            assert err == b"", err
            assert b"Apply?" not in out and b"Apply?" not in err, (out, err)
            assert API_KEY.encode("utf-8") not in out + err, (out, err)

            assert target.read_bytes() == BEFORE.encode("utf-8"), target.read_bytes()
            after = target.stat()
            assert (
                after.st_ino,
                after.st_mode,
                after.st_size,
                after.st_mtime_ns,
            ) == (
                before.st_ino,
                before.st_mode,
                before.st_size,
                before.st_mtime_ns,
            ), (after, before)
            assert sorted(path.name for path in workspace.iterdir()) == [TARGET], list(
                workspace.iterdir()
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary_path = Path(sys.argv[1]).resolve(strict=True)
    check(binary_path)
    print("OK: dry-run edit uses the exact custom model, accepts SSE, and leaves files untouched")
