#!/usr/bin/env python3
"""Tests for newly registered and implemented flags on `ask` and `chat`."""

import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


def start_fake_ollama(reply_fn):
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            idx = len(requests)
            requests.append(body)
            payload = reply_fn(idx, body)
            data = payload.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, requests


def sse_text(content: str) -> str:
    chunk = {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}]}
    done = {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    return f"data: {json.dumps(chunk)}\n\ndata: {json.dumps(done)}\n\ndata: [DONE]\n\n"


def sse_tool_call(call_id: str, name: str, args: dict) -> str:
    chunk = {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [{
            "index": 0,
            "delta": {
                "tool_calls": [{
                    "index": 0,
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }],
            },
            "finish_reason": None,
        }],
    }
    done = {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
    return f"data: {json.dumps(chunk)}\n\ndata: {json.dumps(done)}\n\ndata: [DONE]\n\n"


def make_env(root: Path, base_url: str) -> dict[str, str]:
    home = root / "home"
    xdg = root / "xdg"
    cfg_dir = xdg / "term-llm"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text(
        f"default_provider: ollama\n"
        f"providers:\n"
        f"  ollama:\n"
        f"    type: ollama\n"
        f"    model: main-model\n"
        f"    fast_model: fast-model\n"
        f"    base_url: {base_url}\n",
        encoding="utf-8",
    )
    (cfg_dir / "config.yaml").chmod(0o600)
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "XDG_DATA_HOME": str(root / "data"),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }


def test_help_surfaces(binary: str):
    with tempfile.TemporaryDirectory(prefix="ask-chat-help-") as td:
        env = {"HOME": td, "PATH": "/usr/bin:/bin", "XDG_CONFIG_HOME": f"{td}/xdg"}
        ask_flags = (
            "--debug", "--read-dir", "--write-dir", "--shell-allow",
            "--allow-project-skill-tools", "--persistent", "--progressive",
            "--stop-when", "--continue-with", "--fast", "--user", "--session-origin",
        )
        chat_flags = (
            "--debug", "--read-dir", "--write-dir", "--shell-allow",
            "--allow-project-skill-tools", "--auto-send", "--text", "--user",
        )
        for sub, expected in (("ask", ask_flags), ("chat", chat_flags)):
            p = subprocess.run([binary, sub, "--help"], env=env, cwd=td, capture_output=True, text=True, timeout=15)
            assert p.returncode == 0, (sub, p.returncode, p.stderr)
            for flag in expected:
                assert flag in p.stdout, (sub, flag, p.stdout)


def test_ask_flags_validation_fast_debug_user_and_read_dir(binary: str):
    def reply(idx, body):
        # If the model receives a read_file tool result, return it verbatim.
        tool_msgs = [m for m in body.get("messages", []) if m.get("role") == "tool"]
        if tool_msgs:
            return sse_text(f"TOOL_RESULT:{tool_msgs[-1]['content']}")
        if body.get("tools"):
            # Request reading an outside file passed in the user prompt.
            user_text = " ".join(m["content"] for m in body["messages"] if m["role"] == "user")
            if "READ_OUTSIDE:" in user_text:
                target = user_text.split("READ_OUTSIDE:", 1)[1].strip()
                return sse_tool_call("call_1", "read_file", {"path": target})
        return sse_text(f"model={body.get('model')}")

    srv, reqs = start_fake_ollama(reply)
    try:
        with tempfile.TemporaryDirectory(prefix="ask-flags-") as td:
            root = Path(td)
            work = root / "work"
            work.mkdir()
            outside = root / "outside"
            outside.mkdir()
            secret = outside / "note.txt"
            secret.write_text("OUTSIDE_NOTE_OK\n", encoding="utf-8")
            env = make_env(root, f"http://127.0.0.1:{srv.server_port}/v1")

            # 1. Progressive & persistent validation fails closed before contacting provider
            for bad_args, want_err in (
                (["--stop-when", "done", "hi"], "--stop-when requires --progressive"),
                (["--continue-with", "more", "hi"], "--continue-with requires --progressive"),
                (["--persistent", "--progressive", "hi"], "--persistent requires one root turn, not --progressive"),
                (["--progressive", "--stop-when", "bogus", "hi"], "invalid --stop-when"),
                (["--progressive", "--stop-when", "done", "--continue-with", "more", "hi"], "--continue-with requires --stop-when timeout"),
                (["--user", "", "hi"], "invalid --user"),
                (["--user", "bad\nname", "hi"], "invalid --user"),
                (["--user", "x" * 129, "hi"], "invalid --user"),
            ):
                p = subprocess.run([binary, "ask", "--no-session", "--text", *bad_args],
                                   cwd=str(work), env=env, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=15)
                assert p.returncode != 0, (bad_args, p.stdout, p.stderr)
                assert want_err in p.stderr, (bad_args, want_err, p.stderr)
            assert len(reqs) == 0, "validation failures must not contact provider"

            # 2. --fast + --debug + --user + --session-origin + --allow-project-skill-tools
            p_fast = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--fast", "--debug",
                 "--user", "  canary nick kroll  ", "--session-origin", "my-bot",
                 "--allow-project-skill-tools", "hello"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=15,
            )
            assert p_fast.returncode == 0, (p_fast.returncode, p_fast.stdout, p_fast.stderr)
            assert "model=fast-model" in p_fast.stdout, p_fast.stdout
            assert "[debug] ask provider=ollama model=fast-model" in p_fast.stderr, p_fast.stderr
            wire = json.dumps(reqs[-1])
            assert "canary nick kroll" not in wire, f"--user leaked to provider: {wire}"
            assert "canary nick kroll" not in p_fast.stderr, f"--user leaked to stderr: {p_fast.stderr}"

            # 3. --read-dir allows reading outside dir (and without it, outside read is denied)
            p_denied = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "read_file",
                 f"READ_OUTSIDE:{secret}"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=15,
            )
            assert "OUTSIDE_NOTE_OK" not in p_denied.stdout, "outside file must be denied without --read-dir"

            p_allowed = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "read_file",
                 "--read-dir", str(outside), f"READ_OUTSIDE:{secret}"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=15,
            )
            assert p_allowed.returncode == 0, (p_allowed.returncode, p_allowed.stdout, p_allowed.stderr)
            assert "OUTSIDE_NOTE_OK" in p_allowed.stdout, p_allowed.stdout
    finally:
        srv.shutdown()


def test_chat_user_validation_text_debug_and_auto_send(binary: str):
    def reply(idx, body):
        user_msgs = [m["content"] for m in body.get("messages", []) if m.get("role") == "user"]
        return sse_text(f"reply-{idx + 1}:{'|'.join(user_msgs)}")

    srv, reqs = start_fake_ollama(reply)
    try:
        with tempfile.TemporaryDirectory(prefix="chat-flags-") as td:
            root = Path(td)
            env = make_env(root, f"http://127.0.0.1:{srv.server_port}/v1")

            # 1. Invalid --user fails BEFORE TTY check (even non-TTY!)
            for bad_user in ("", "bad\nname", "x" * 129):
                p_bad = subprocess.run(
                    [binary, "chat", "--no-session", "--user", bad_user],
                    cwd=td, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=15,
                )
                assert p_bad.returncode != 0
                assert "invalid --user" in p_bad.stderr, (bad_user, p_bad.stderr)
            assert len(reqs) == 0

            # 2. --auto-send runs non-interactively, sends both turns with history, honors --text, --debug, --user
            p_auto = subprocess.run(
                [binary, "chat", "--no-session", "--text", "--debug",
                 "--user", "  canary chat user  ",
                 "--auto-send", "first msg", "--auto-send", "second msg"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p_auto.returncode == 0, (p_auto.returncode, p_auto.stdout, p_auto.stderr)
            assert "reply-1:first msg" in p_auto.stdout, p_auto.stdout
            assert "reply-2:first msg|second msg" in p_auto.stdout, p_auto.stdout
            assert "[debug] chat provider=ollama model=main-model" in p_auto.stderr, p_auto.stderr
            assert len(reqs) == 2
            for req in reqs:
                wire = json.dumps(req)
                assert "canary chat user" not in wire, f"--user leaked to provider: {wire}"
    finally:
        srv.shutdown()


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_help_surfaces(binary)
    test_ask_flags_validation_fast_debug_user_and_read_dir(binary)
    test_chat_user_validation_text_debug_and_auto_send(binary)
    print("OK: ask and chat flags")
