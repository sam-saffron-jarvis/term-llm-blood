#!/usr/bin/env python3
"""Tests for newly registered and implemented flags on `exec`, `edit`, and `loop`."""

import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time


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
            if isinstance(payload, str):
                data = payload.encode("utf-8")
                ctype = "text/event-stream"
            else:
                data = json.dumps(payload).encode("utf-8")
                ctype = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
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


def json_exec_tool(cmd: str) -> dict:
    args = json.dumps({"suggestions": [{"command": cmd, "explanation": "demo", "likelihood": 10}]})
    return {
        "id": "c1",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "suggest_commands", "arguments": args},
                }],
            },
            "finish_reason": "tool_calls",
        }],
    }


def make_env(root: Path, base_url: str) -> dict[str, str]:
    home = root / "home"
    xdg = root / "xdg"
    cfg_dir = xdg / "term-llm"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text(
        f"default_provider: ollama\nproviders:\n  ollama:\n    type: ollama\n    model: fixture\n    base_url: {base_url}\n",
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
    with tempfile.TemporaryDirectory(prefix="flags-help-") as td:
        root = Path(td)
        env = {"HOME": td, "PATH": "/usr/bin:/bin", "XDG_CONFIG_HOME": f"{td}/xdg"}
        for sub, expected in (
            ("exec", ("--debug", "--skills", "--mcp", "--max-turns", "--search", "--tools", "--approval", "--yolo")),
            ("edit", ("--debug", "--skills", "--mcp", "--tools", "--approval", "--yolo", "--read-dir")),
            ("loop", ("--done", "--agent", "--debug", "--max-turns", "--search", "--mcp", "--approval", "--yolo")),
        ):
            p = subprocess.run([binary, sub, "--help"], env=env, cwd=td, capture_output=True, text=True, timeout=15)
            assert p.returncode == 0, (sub, p.returncode, p.stderr)
            for flag in expected:
                assert flag in p.stdout, (sub, flag, p.stdout)


def test_loop_done_agent_and_debug(binary: str):
    def reply(idx, body):
        return sse_text(f"iter-{idx + 1}")

    srv, reqs = start_fake_ollama(reply)
    try:
        with tempfile.TemporaryDirectory(prefix="loop-flags-") as td:
            root = Path(td)
            env = make_env(root, f"http://127.0.0.1:{srv.server_port}")

            # 1. --done command already true -> exits immediately with 0 iterations and 0 HTTP calls.
            p0 = subprocess.run(
                [binary, "loop", "--no-session", "--no-search", "--done", "true", "say hi"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p0.returncode == 0 and "Done condition met after 0 iterations" in p0.stderr, (p0.returncode, p0.stderr)
            assert len(reqs) == 0

            # 2. --done command turns true on 2nd check, with @agent + --debug!
            flag_file = root / "flag.txt"
            cmd = f'test -f "{flag_file}" || (touch "{flag_file}" && exit 1)'
            # Create a custom user agent so we verify its system.md is sent to the model.
            ag_dir = root / "xdg" / "term-llm" / "agents" / "loop-helper"
            ag_dir.mkdir(parents=True)
            (ag_dir / "agent.yaml").write_text("name: loop-helper\ndescription: test\n", encoding="utf-8")
            (ag_dir / "system.md").write_text("UNIQUE_LOOP_AGENT_SYSTEM_PROMPT", encoding="utf-8")

            p1 = subprocess.run(
                [binary, "loop", "--no-session", "--no-search", "--debug", "--max-turns", "10", "--done", cmd, "@loop-helper", "do work"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p1.returncode == 0, (p1.returncode, p1.stdout, p1.stderr)
            assert "iter-1" in p1.stdout, p1.stdout
            assert "[debug] loop " in p1.stderr, p1.stderr
            assert "Done condition met after 1 iterations" in p1.stderr, p1.stderr
            assert len(reqs) == 1
            sys_msgs = [m["content"] for m in reqs[0]["messages"] if m["role"] == "system"]
            assert any("UNIQUE_LOOP_AGENT_SYSTEM_PROMPT" in s for s in sys_msgs), sys_msgs
    finally:
        srv.shutdown()


def test_exec_and_edit_debug_skills_and_yolo(binary: str):
    def reply(idx, body):
        if body.get("tools"):
            return json_exec_tool("echo hello")
        return sse_text("[FILE: sample.txt]\n<<<<<<< SEARCH\nold\n=======\nnew\n>>>>>>> REPLACE\n[/FILE]\n")

    srv, reqs = start_fake_ollama(reply)
    try:
        with tempfile.TemporaryDirectory(prefix="exec-edit-flags-") as td:
            root = Path(td)
            env = make_env(root, f"http://127.0.0.1:{srv.server_port}/v1")

            # Install a user skill to verify --skills preloading in both exec and edit.
            sk_dir = root / "xdg" / "term-llm" / "skills" / "flag-skill"
            sk_dir.mkdir(parents=True)
            (sk_dir / "SKILL.md").write_text(
                "---\nname: flag-skill\ndescription: test skill\n---\nUNIQUE_PRELOADED_SKILL_BODY\n",
                encoding="utf-8",
            )

            # 1. `exec --print-only --auto-pick --debug --skills flag-skill`
            p_ex = subprocess.run(
                [binary, "exec", "--print-only", "--auto-pick", "--debug", "--skills", "flag-skill", "--max-turns", "10", "say hello"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p_ex.returncode == 0, (p_ex.returncode, p_ex.stdout, p_ex.stderr)
            assert "echo hello" in p_ex.stdout, p_ex.stdout
            assert "[debug] exec " in p_ex.stderr, p_ex.stderr
            exec_sys = " ".join(m["content"] for m in reqs[-1]["messages"] if m["role"] == "system")
            assert "UNIQUE_PRELOADED_SKILL_BODY" in exec_sys, exec_sys

            # 2. `edit --dry-run --debug --skills flag-skill` (does NOT modify target)
            target = root / "sample.txt"
            target.write_text("old\n", encoding="utf-8")
            p_ed_dry = subprocess.run(
                [binary, "edit", "--dry-run", "--debug", "--skills", "flag-skill", "-f", "sample.txt", "change old to new"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p_ed_dry.returncode == 0, (p_ed_dry.returncode, p_ed_dry.stdout, p_ed_dry.stderr)
            assert "[debug] edit " in p_ed_dry.stderr, p_ed_dry.stderr
            assert target.read_text(encoding="utf-8") == "old\n", "--dry-run must not modify file"
            edit_user = " ".join(m["content"] for m in reqs[-1]["messages"] if m["role"] == "user")
            assert "UNIQUE_PRELOADED_SKILL_BODY" in edit_user, edit_user

            # 3. `edit --yolo` without TTY previews and does NOT modify file (matching safer non-TTY rule).
            p_ed_yolo = subprocess.run(
                [binary, "edit", "--yolo", "-f", "sample.txt", "change old to new"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p_ed_yolo.returncode == 0, (p_ed_yolo.returncode, p_ed_yolo.stdout, p_ed_yolo.stderr)
            assert "preview only" in p_ed_yolo.stderr, p_ed_yolo.stderr
            assert target.read_text(encoding="utf-8") == "old\n", "non-TTY edit --yolo must not write file"

            # 4. `edit --yolo` on a real PTY still prompts for confirmation and does NOT write when declined ('n').
            master, slave = pty.openpty()
            try:
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
                tty_env = dict(env, TERM="xterm-256color")
                proc = subprocess.Popen(
                    [binary, "edit", "--yolo", "-f", "sample.txt", "change old to new"],
                    cwd=td, env=tty_env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                )
                os.close(slave)
                slave = -1
                captured = b""
                deadline = time.time() + 10
                sent_no = False
                while time.time() < deadline and proc.poll() is None:
                    r, _, _ = select.select([master], [], [], 0.1)
                    if r:
                        try:
                            chunk = os.read(master, 65536)
                            if chunk:
                                captured += chunk
                        except OSError:
                            break
                    if not sent_no and (b"sample.txt" in captured or b"+new" in captured or len(captured) > 40):
                        # File must still be untouched while waiting for review confirmation!
                        assert target.read_text(encoding="utf-8") == "old\n", "edit --yolo must wait for review confirmation"
                        os.write(master, b"n")
                        sent_no = True
                proc.wait(timeout=5)
                assert sent_no, f"edit --yolo did not show interactive review prompt: {captured!r}"
                assert proc.returncode == 2, (proc.returncode, captured)
                assert target.read_text(encoding="utf-8") == "old\n", "declined edit --yolo must not modify file"
            finally:
                if slave >= 0:
                    os.close(slave)
                os.close(master)

            # 5. `exec --approval/--auto/--yolo` fail closed (local tools not wired in exec).
            before_reqs = len(reqs)
            for flag_args in (["--yolo"], ["--auto"], ["--approval", "yolo"]):
                p_ex_bad = subprocess.run(
                    [binary, "exec", "--print-only", *flag_args, "list files"],
                    cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
                )
                assert p_ex_bad.returncode != 0, (flag_args, p_ex_bad.stdout, p_ex_bad.stderr)
                assert "exec approval flags" in p_ex_bad.stderr, (flag_args, p_ex_bad.stderr)
            assert len(reqs) == before_reqs, "exec approval rejection must not contact provider"
    finally:
        srv.shutdown()


def test_loop_done_ctrl_c_reaps_children(binary: str):
    """Ctrl-C while `loop --done` runs must exit promptly and leave no background child behind."""
    srv, _ = start_fake_ollama(lambda idx, body: sse_text("unused"))
    try:
        with tempfile.TemporaryDirectory(prefix="loop-done-sigint-") as td:
            root = Path(td)
            env = make_env(root, f"http://127.0.0.1:{srv.server_port}/v1")
            pid_file = root / "child.pid"
            done_cmd = f'sleep 60 & echo $! > "{pid_file}"; wait'
            proc = subprocess.Popen(
                [binary, "loop", "--no-session", "--no-search", "--done", done_cmd, "go"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            # Wait until background sleep writes its PID.
            deadline = time.time() + 10
            child_pid = 0
            while time.time() < deadline:
                if pid_file.exists():
                    txt = pid_file.read_text(encoding="utf-8").strip()
                    if txt.isdigit():
                        child_pid = int(txt)
                        break
                time.sleep(0.05)
            assert child_pid > 0, "done command did not start background child"
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=10)
            # Verify the background child process is dead (reaped or zombie Z/X).
            def proc_alive(pid: int) -> bool:
                try:
                    stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
                except FileNotFoundError:
                    return False
                end = stat_txt.rfind(")")
                if end < 0:
                    return False
                fields = stat_txt[end + 1:].split()
                return bool(fields) and fields[0] not in ("Z", "X")

            alive = True
            for _ in range(40):
                if not proc_alive(child_pid):
                    alive = False
                    break
                time.sleep(0.05)
            if alive:
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            assert not alive, f"background child PID {child_pid} survived Ctrl-C during loop --done"
    finally:
        srv.shutdown()


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_help_surfaces(binary)
    test_loop_done_agent_and_debug(binary)
    test_exec_and_edit_debug_skills_and_yolo(binary)
    test_loop_done_ctrl_c_reaps_children(binary)
    print("OK: exec, edit, and loop flags")
