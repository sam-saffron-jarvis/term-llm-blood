#!/usr/bin/env python3
"""Tests for newly registered and implemented flags on `exec`, `edit`, and `loop`."""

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

            # 3. `edit --yolo` applies without interactive prompt
            p_ed_yolo = subprocess.run(
                [binary, "edit", "--yolo", "-f", "sample.txt", "change old to new"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
            assert p_ed_yolo.returncode == 0, (p_ed_yolo.returncode, p_ed_yolo.stdout, p_ed_yolo.stderr)
            assert target.read_text(encoding="utf-8") == "new\n", "--yolo should apply edit"
    finally:
        srv.shutdown()


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_help_surfaces(binary)
    test_loop_done_agent_and_debug(binary)
    test_exec_and_edit_debug_skills_and_yolo(binary)
    print("OK: exec, edit, and loop flags")
