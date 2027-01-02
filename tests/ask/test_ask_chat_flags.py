#!/usr/bin/env python3
"""Tests for newly registered and implemented flags on `ask` and `chat`."""

import http.server
import json
import os
from pathlib import Path
import sqlite3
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

            # 1. Progressive, persistent & allow-project-skill-tools validation fails closed before contacting provider
            for bad_args, want_err in (
                (["--stop-when", "done", "hi"], "--stop-when requires --progressive"),
                (["--continue-with", "more", "hi"], "--continue-with requires --progressive"),
                (["--persistent", "--progressive", "hi"], "--persistent requires one root turn, not --progressive"),
                (["--progressive", "--stop-when", "bogus", "hi"], "invalid --stop-when"),
                (["--progressive", "--stop-when", "done", "--continue-with", "more", "hi"], "--continue-with requires --stop-when timeout"),
                (["--persistent", "hi"], "--persistent is not yet supported in Blood"),
                (["--allow-project-skill-tools", "hi"], "--allow-project-skill-tools is not yet supported"),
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

            # 2. --fast + --debug + --user + --session-origin
            p_fast = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--fast", "--debug",
                 "--user", "  canary nick kroll  ", "--session-origin", "my-bot",
                 "hello"],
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


def test_write_dir_shell_allow_origin_user_and_headless_autosend(binary: str):
    """Covers feedback items 1, 2, 3, 6, and --shell-allow on openai_compatible + sessions.db."""
    script = []

    def reply(idx, body):
        item = script.pop(0) if script else "ok"
        if isinstance(item, str):
            return sse_text(item)
        return sse_tool_call("c1", item[0], item[1])

    srv, reqs = start_fake_ollama(reply)
    try:
        with tempfile.TemporaryDirectory(prefix="ask-chat-fb-") as td:
            root = Path(td)
            work = root / "work"
            out_dir = root / "out"
            other_dir = root / "other"
            work.mkdir()
            out_dir.mkdir()
            other_dir.mkdir()
            # Symlink inside out_dir pointing outside to other_dir
            escape_link = out_dir / "escape_link"
            escape_link.symlink_to(other_dir / "pwned.txt")

            cfg_dir = root / "xdg" / "term-llm"
            cfg_dir.mkdir(parents=True)
            data_dir = root / "data"
            data_dir.mkdir()
            (cfg_dir / "config.yaml").write_text(
                f"default_provider: o\n"
                f"providers:\n"
                f"  o:\n"
                f"    type: openai_compatible\n"
                f"    base_url: http://127.0.0.1:{srv.server_port}/v1\n"
                f"    model: m\n"
                f"    api_key: k\n",
                encoding="utf-8",
            )
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(root),
                "XDG_CONFIG_HOME": str(root / "xdg"),
                "XDG_DATA_HOME": str(data_dir),
                "TERM": "dumb",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }

            # 1. --write-dir: write inside DIR succeeds; outside DIR denied; symlink escaping DIR denied.
            reqs.clear()
            script[:] = [("write_file", {"path": str(out_dir / "a.txt"), "content": "hello"}), "ok"]
            p = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "write_file", "--write-dir", str(out_dir), "w"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p.returncode == 0, (p.stdout, p.stderr)
            assert (out_dir / "a.txt").read_text(encoding="utf-8") == "hello"

            reqs.clear()
            script[:] = [("write_file", {"path": str(other_dir / "denied.txt"), "content": "bad"}), "ok"]
            p_out = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "write_file", "--write-dir", str(out_dir), "w"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert not (other_dir / "denied.txt").exists(), "write outside --write-dir must be denied"

            reqs.clear()
            script[:] = [("write_file", {"path": str(escape_link), "content": "bad"}), "ok"]
            p_sym = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "write_file", "--write-dir", str(out_dir), "w"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert not (other_dir / "pwned.txt").exists(), "symlink escape inside --write-dir must be denied"

            # 2. --shell-allow: simple allowed succeeds; disallowed and chained escape (`ls . ; touch x`) refused.
            reqs.clear()
            script[:] = [("shell", {"command": f"touch {out_dir / 'sh_ok'}"}), "ok"]
            p_sh1 = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "shell", "--shell-allow", "touch *", "run"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p_sh1.returncode == 0, (p_sh1.stdout, p_sh1.stderr)
            assert (out_dir / "sh_ok").exists(), "allowed shell command should run"

            reqs.clear()
            script[:] = [("shell", {"command": f"touch {out_dir / 'sh_no'}"}), "ok"]
            subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "shell", "--shell-allow", "ls *", "run"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert not (out_dir / "sh_no").exists(), "disallowed shell command must not run"

            reqs.clear()
            script[:] = [("shell", {"command": f"ls . ; touch {out_dir / 'sh_escape'}"}), "ok"]
            subprocess.run(
                [binary, "ask", "--no-session", "--text", "--tools", "shell", "--shell-allow", "ls *", "run"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert not (out_dir / "sh_escape").exists(), "chained shell escape must be refused under ls *"

            # 3. ask --session-origin bot --user Ann persists origin, author_id, created_by, and authors row.
            reqs.clear()
            script[:] = ["ok"]
            p_orig = subprocess.run(
                [binary, "ask", "--text", "--user", "  Ann  ", "--session-origin", "bot", "hi"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p_orig.returncode == 0, (p_orig.stdout, p_orig.stderr)
            assert "Ann" not in json.dumps(reqs[-1]), "user must never be sent to provider"
            db_path = data_dir / "term-llm" / "sessions.db"
            con = sqlite3.connect(str(db_path))
            try:
                sess_rows = con.execute("SELECT origin, created_by FROM sessions").fetchall()
                assert sess_rows == [("bot", "Ann")], sess_rows
                msg_rows = con.execute("SELECT role, author_id FROM messages ORDER BY id").fetchall()
                assert msg_rows == [("user", "Ann"), ("assistant", "")], msg_rows
                author_rows = con.execute("SELECT id, display_name FROM authors").fetchall()
                assert author_rows == [("Ann", "Ann")], author_rows
            finally:
                con.close()

            # 4. chat --auto-send without a terminal on openai_compatible + saved session sends request & saves author!
            reqs.clear()
            script[:] = ["hello from headless"]
            p_chat = subprocess.run(
                [binary, "chat", "--user", "Bob", "--auto-send", "hi"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p_chat.returncode == 0, (p_chat.returncode, p_chat.stdout, p_chat.stderr)
            assert len(reqs) == 1, f"expected 1 provider request, got {len(reqs)}"
            assert "hello from headless" in p_chat.stdout, p_chat.stdout
            assert "Bob" not in json.dumps(reqs[-1]), "chat --user must never be sent to provider"
            con = sqlite3.connect(str(db_path))
            try:
                bob_msgs = con.execute("SELECT role, author_id FROM messages WHERE author_id = 'Bob'").fetchall()
                assert bob_msgs == [("user", "Bob")], bob_msgs
            finally:
                con.close()

            # 5. chat --auto-send with a tool call needing approval denies it cleanly without hanging!
            # 5a. Under --approval prompt (interactive approval unavailable without TTY):
            reqs.clear()
            script[:] = [("shell", {"command": f"touch {out_dir / 'chat_denied_prompt'}"}), "prompt denied"]
            p_chat_prompt = subprocess.run(
                [binary, "chat", "--no-session", "--approval", "prompt", "--tools", "shell", "--auto-send", "run shell"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p_chat_prompt.returncode == 0, (p_chat_prompt.returncode, p_chat_prompt.stdout, p_chat_prompt.stderr)
            assert not (out_dir / "chat_denied_prompt").exists(), "unapproved shell call in headless auto-send prompt mode must not run"
            assert "prompt denied" in p_chat_prompt.stdout, p_chat_prompt.stdout

            # 5b. Under default auto (Guardian review in headless mode without hanging on stdin):
            reqs.clear()
            script[:] = [("shell", {"command": f"touch {out_dir / 'chat_denied_auto'}"}), "invalid-guardian", "auto denied"]
            p_chat_tool = subprocess.run(
                [binary, "chat", "--no-session", "--tools", "shell", "--auto-send", "run shell"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p_chat_tool.returncode == 0, (p_chat_tool.returncode, p_chat_tool.stdout, p_chat_tool.stderr)
            assert not (out_dir / "chat_denied_auto").exists(), "unapproved shell call in headless auto-send auto mode must not run"
            assert "auto denied" in p_chat_tool.stdout, p_chat_tool.stdout

            # 6. chat --allow-project-skill-tools fails closed without sending any request.
            reqs.clear()
            p_pst = subprocess.run(
                [binary, "chat", "--no-session", "--allow-project-skill-tools", "--auto-send", "hi"],
                cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p_pst.returncode != 0 and "--allow-project-skill-tools" in p_pst.stderr
            assert len(reqs) == 0
    finally:
        srv.shutdown()


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_help_surfaces(binary)
    test_ask_flags_validation_fast_debug_user_and_read_dir(binary)
    test_chat_user_validation_text_debug_and_auto_send(binary)
    test_write_dir_shell_allow_origin_user_and_headless_autosend(binary)
    print("OK: ask and chat flags")
