#!/usr/bin/env python3
"""A41/g12: preview a coordinated literal edit with Go or native Blood."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading


MODEL = "fixture"
REQUEST = "uppercase both"
ORIGINALS = {"a.txt": "alpha\n", "b.txt": "beta\n"}
NATIVE = "/api/chat"
COMPAT = "/v1/chat/completions"
FILE_BLOCK = re.compile(r"^\[FILE: ([^\n]+)\]\n(.*?)^\[/FILE\]$", re.M | re.S)
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
PREVIEW_HEADER = re.compile(r"^(?:Edit: |\+\+\+ )(.+)$", re.M)


def proposals(root, request):
    user = request["messages"][-1]
    assert request["model"] == MODEL and user["role"] == "user"
    prompt = user["content"]
    # Determine labels from the actual prompt grammar, not the executable or route.
    if prompt.lstrip().startswith("{"):
        payload = json.loads(prompt)
        assert payload["request"] == REQUEST
        snapshots = [(target["target"], target["snapshot"]) for target in payload["targets"]]
    else:
        assert f"Request: {REQUEST}" in prompt.splitlines()
        snapshots = FILE_BLOCK.findall(prompt)

    assert len(snapshots) == len(ORIGINALS), snapshots
    labels = {}
    blocks = []
    for label, snapshot in snapshots:
        name = Path(label).name
        assert name in ORIGINALS and label in (name, str(root / name)), label
        assert name not in labels and snapshot == ORIGINALS[name], (label, snapshot)
        labels[name] = label
        old = snapshot.removesuffix("\n")
        blocks.append(f"[FILE: {label}]\n<<<<<<< SEARCH\n{old}\n=======\n"
                      f"{old.upper()}\n>>>>>>> REPLACE\n[/FILE]\n")
    return labels, "\n".join(blocks)


def stream(route, reply):
    if route == NATIVE:
        rows = [
            {"model": MODEL, "message": {"role": "assistant", "content": reply}, "done": False},
            {"model": MODEL, "message": {"role": "assistant", "content": ""}, "done": True,
             "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 5},
        ]
        return "application/x-ndjson", "".join(json.dumps(row) + "\n" for row in rows)
    header = {"id": "a41-fixture", "model": MODEL, "object": "chat.completion.chunk"}
    rows = [
        dict(header, choices=[{"index": 0, "delta": {"role": "assistant", "content": reply},
                               "finish_reason": None}]),
        dict(header, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
    ]
    return "text/event-stream", "".join(f"data: {json.dumps(row)}\n\n" for row in rows) + "data: [DONE]\n\n"


class OllamaFixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path not in (NATIVE, COMPAT):
            self.send_error(404)
            return
        self.server.requests.append(self.path)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            assert 0 < size <= 1024 * 1024, size
            request = json.loads(self.rfile.read(size))
            labels, reply = proposals(self.server.root, request)
        except (AssertionError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            self.server.errors.append(repr(exc))
            self.send_error(400)
            return

        mime, body = stream(self.path, reply)
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self.server.accepted.append(labels)


def check_preview(stdout, labels):
    # Go renders colored, line-numbered additions; Blood prints a raw patch.
    text = ANSI.sub("", stdout.decode("utf-8"))
    headers = list(PREVIEW_HEADER.finditer(text))
    assert len(headers) == len(labels), text
    sections = {}
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        sections[header[1]] = text[header.end():end]
    assert set(sections) == set(labels.values()), text
    for name, label in labels.items():
        new = ORIGINALS[name].strip().upper()
        assert re.search(rf"^(?: *\d+)?\+ *{new} *$", sections[label], re.M), text
    assert "Apply?" not in text, text


def target_state(path):
    st = path.stat()
    return path.read_bytes(), st.st_ino, st.st_mtime_ns, st.st_ctime_ns


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a41-edit-") as tmp:
        home = Path(tmp).resolve()
        root = home / "workspace"
        root.mkdir()
        for name, before in ORIGINALS.items():
            (root / name).write_bytes(before.encode("ascii"))
        before_states = {name: target_state(root / name) for name in ORIGINALS}

        with HTTPServer(("127.0.0.1", 0), OllamaFixture) as server:
            server.root = root
            server.requests = []
            server.accepted = []
            server.errors = []
            base = f"http://127.0.0.1:{server.server_port}"
            config = home / "config" / "term-llm"
            config.mkdir(parents=True)
            (config / "config.yaml").write_text(
                "default_provider: ollama\nproviders:\n  ollama:\n    type: ollama\n"
                f"    model: {MODEL}\n    base_url: {base}\n", encoding="utf-8")
            env = {"PATH": os.defpath, "HOME": str(home), "XDG_CONFIG_HOME": str(config.parent),
                   "XDG_DATA_HOME": str(home / "data"), "XDG_CACHE_HOME": str(home / "cache"),
                   "XDG_STATE_HOME": str(home / "state"), "TERM_LLM_SKIP_UPDATE_CHECK": "1",
                   "HTTP_PROXY": base, "HTTPS_PROXY": base, "NO_PROXY": "127.0.0.1",
                   "LC_ALL": "C.UTF-8", "TERM": "dumb"}
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    [str(exe), "edit", "-p", f"ollama:{MODEL}", "--diff-format=replace",
                     "--dry-run", "-f", "a.txt", "-f", "b.txt", REQUEST],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
            finally:
                server.shutdown()
                thread.join()
            assert result.returncode == 0, (result.returncode, result.stdout, result.stderr, server.errors)
            assert len(server.requests) == len(server.accepted) == 1 and not server.errors, (
                server.requests, server.accepted, server.errors)
            check_preview(result.stdout, server.accepted[0])
        for name, before in before_states.items():
            assert target_state(root / name) == before, f"dry-run changed {name}"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_multi_file_journey.py /absolute/executable")
    journey(Path(sys.argv[1]))
    print("OK: one coordinated edit previews both changes without writing either target")
