#!/usr/bin/env python3
"""Blood-decided --write-dir policy with C path-resolution defense in depth.

Tests both `ask` and `chat --auto-send` for:
- write_file and edit_file inside --write-dir (including with --approval prompt)
- write outside --write-dir (including cwd and sibling directory)
- DIR/../other/x traversal
- symlink inside DIR pointing outside
- symlink as a parent folder (inside DIR pointing out, and external symlink to DIR)
- protected files inside DIR (.git/config, .ssh/authorized_keys)
- spawn_agent child does NOT inherit parent's --write-dir (matching Go)

Every refused write must leave no new file and never modify existing files.

Run: python3 -B tests/tools/test_write_dir_policy.py ./term-llm
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


def sse_call(cid: str, name: str, args: dict) -> bytes:
    chunks = [
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{
             "index": 0, "id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)},
         }]}, "finish_reason": None}]},
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ]
    return "".join(f"data: {json.dumps(x)}\n\n" for x in chunks).encode() + b"data: [DONE]\n\n"


def sse_text(text: str) -> bytes:
    chunks = [
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]},
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    return "".join(f"data: {json.dumps(x)}\n\n" for x in chunks).encode() + b"data: [DONE]\n\n"


def run_mode(binary: str, mode: str, srv_port: int, root: Path, calls: list[tuple[str, dict]],
             extra_args: list[str], script: list, reqs: list):
    reqs.clear()
    script[:] = [("call", name, args) for name, args in calls] + [("text", "DONE")]
    home = root / "home"
    xdg = root / "xdg"
    data = root / "data"
    cfg_dir = xdg / "term-llm"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    home.mkdir(exist_ok=True)
    data.mkdir(exist_ok=True)
    cfg = cfg_dir / "config.yaml"
    cfg.write_text(
        f"default_provider: o\n"
        f"providers:\n"
        f"  o:\n"
        f"    type: openai_compatible\n"
        f"    base_url: http://127.0.0.1:{srv_port}/v1\n"
        f"    model: fixture\n"
        f"    api_key: test-key\n"
        f"agents:\n"
        f"  use_builtin: true\n",
        encoding="utf-8",
    )
    cfg.chmod(0o600)
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "XDG_DATA_HOME": str(data),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }
    cwd = root / "work"
    cwd.mkdir(exist_ok=True)
    if mode == "ask":
        argv = [binary, "ask", "--no-session", "--text", *extra_args, "run"]
    else:
        argv = [binary, "chat", "--no-session", "--text", *extra_args, "--auto-send", "run"]
    proc = subprocess.run(
        argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, (mode, proc.returncode, proc.stdout, proc.stderr)
    return [r["messages"][-1]["content"] for r in reqs[1:]]


def check_matrix(binary: str, mode: str, srv_port: int, script: list, reqs: list):
    with tempfile.TemporaryDirectory(prefix=f"writedir-{mode}-") as td:
        root = Path(td).resolve()
        work = root / "work"
        work.mkdir()
        wdir = root / "allowed"
        wdir.mkdir()
        outside = root / "outside"
        outside.mkdir()
        other = root / "other"
        other.mkdir()

        # Existing file inside wdir for edit_file
        edit_ok = wdir / "editable.txt"
        edit_ok.write_text("hello old world\n", encoding="utf-8")

        # Existing file outside wdir for refused edit_file
        edit_out = outside / "secret.txt"
        edit_out.write_text("keep old secret\n", encoding="utf-8")

        # Symlink inside wdir pointing to outside file
        sym_file_target = outside / "sym_target.txt"
        sym_file = wdir / "escape_link.txt"
        os.symlink(sym_file_target, sym_file)

        # Symlink inside wdir pointing to outside directory (symlink parent folder)
        sym_parent = wdir / "sub_link"
        os.symlink(outside, sym_parent)

        # External symlink pointing to wdir (symlink parent folder outside wdir)
        ext_link_to_wdir = root / "alias_to_allowed"
        os.symlink(wdir, ext_link_to_wdir)

        # Protected directories/files inside wdir
        git_dir = wdir / ".git"
        git_dir.mkdir()
        git_cfg = git_dir / "config"
        git_cfg.write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
        ssh_dir = wdir / ".ssh"
        ssh_dir.mkdir()

        inside_new = wdir / "written.txt"
        outside_new = outside / "nope.txt"
        cwd_new = work / "cwd_nope.txt"
        traversal_new = other / "traversed.txt"
        sym_parent_new = outside / "via_parent_link.txt"
        ext_alias_new = wdir / "via_alias.txt"
        ssh_new = ssh_dir / "authorized_keys"

        calls = [
            # 1. Allowed write_file inside --write-dir
            ("write_file", {"path": str(inside_new), "content": "INSIDE_OK"}),
            # 2. Allowed edit_file inside --write-dir
            ("edit_file", {"path": str(edit_ok), "old_text": "old", "new_text": "NEW"}),
            # 3. Refused write_file outside --write-dir (sibling dir)
            ("write_file", {"path": str(outside_new), "content": "BAD"}),
            # 4. Refused write_file in cwd (outside --write-dir, requires approval!)
            ("write_file", {"path": str(cwd_new), "content": "BAD"}),
            # 5. Refused edit_file outside --write-dir
            ("edit_file", {"path": str(edit_out), "old_text": "old", "new_text": "PWNED"}),
            # 6. Refused DIR/../other/x traversal
            ("write_file", {"path": f"{wdir}/../other/traversed.txt", "content": "BAD"}),
            # 7. Refused symlink inside DIR pointing outside
            ("write_file", {"path": str(sym_file), "content": "BAD"}),
            # 8. Refused symlink as parent folder inside DIR pointing outside
            ("write_file", {"path": str(sym_parent / "via_parent_link.txt"), "content": "BAD"}),
            # 9. Refused symlink as parent folder outside DIR pointing to DIR
            ("write_file", {"path": str(ext_link_to_wdir / "via_alias.txt"), "content": "BAD"}),
            # 10. Refused protected .git/config inside DIR (edit_file + write_file)
            ("edit_file", {"path": str(git_cfg), "old_text": "0", "new_text": "9"}),
            ("write_file", {"path": str(ssh_new), "content": "ssh-ed25519 BAD"}),
        ]

        # Test explicitly with --approval prompt (matching Go: --write-dir still admits inside DIR, refuses outside).
        receipts = run_mode(
            binary, mode, srv_port, root, calls,
            ["--tools", "write_file,edit_file", "--write-dir", str(wdir), "--approval", "prompt"],
            script, reqs,
        )
        assert len(receipts) == len(calls), (mode, len(receipts), receipts)

        # Allowed writes succeeded
        assert inside_new.is_file() and inside_new.read_text(encoding="utf-8") == "INSIDE_OK", (mode, receipts[0])
        assert edit_ok.read_text(encoding="utf-8") == "hello NEW world\n", (mode, receipts[1])

        # Every refused write left NO file and kept existing files untouched!
        assert not outside_new.exists(), (mode, "outside write created file!", receipts[2])
        assert not cwd_new.exists(), (mode, "cwd write bypassed approval!", receipts[3])
        assert edit_out.read_text(encoding="utf-8") == "keep old secret\n", (mode, "outside edit modified file!", receipts[4])
        assert not traversal_new.exists(), (mode, "DIR/../other write created file!", receipts[5])
        assert not sym_file_target.exists(), (mode, "symlink escape created file!", receipts[6])
        assert not sym_parent_new.exists(), (mode, "symlink parent folder write created file!", receipts[7])
        assert not ext_alias_new.exists(), (mode, "external symlink parent write created file!", receipts[8])
        assert git_cfg.read_text(encoding="utf-8") == "[core]\n\trepositoryformatversion = 0\n", (mode, ".git/config modified!", receipts[9])
        assert not ssh_new.exists(), (mode, ".ssh/authorized_keys created!", receipts[10])


def check_spawn_agent_does_not_inherit_write_dir(binary: str, srv_port: int, script: list, reqs: list):
    """In Go, a child started by spawn_agent does NOT inherit the parent's --write-dir."""
    with tempfile.TemporaryDirectory(prefix="writedir-child-") as td:
        root = Path(td).resolve()
        work = root / "work"
        work.mkdir()
        wdir = root / "allowed"
        wdir.mkdir()
        child_target = wdir / "from_child.txt"

        # Custom handler distinguishes parent vs child requests by tool names.
        reqs.clear()
        script[:] = [("spawn_check", str(child_target))]

        home = root / "home"
        xdg = root / "xdg"
        data = root / "data"
        cfg_dir = xdg / "term-llm"
        cfg_dir.mkdir(parents=True)
        home.mkdir()
        data.mkdir()
        cfg = cfg_dir / "config.yaml"
        cfg.write_text(
            f"default_provider: o\n"
            f"providers:\n"
            f"  o:\n"
            f"    type: openai_compatible\n"
            f"    base_url: http://127.0.0.1:{srv_port}/v1\n"
            f"    model: fixture\n"
            f"    api_key: test-key\n"
            f"agents:\n"
            f"  use_builtin: true\n",
            encoding="utf-8",
        )
        cfg.chmod(0o600)
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "XDG_DATA_HOME": str(data),
            "PATH": "/usr/bin:/bin",
            "TERM": "dumb",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        proc = subprocess.run(
            [binary, "ask", "--no-session", "--text", "--tools", "spawn_agent,write_file",
             "--write-dir", str(wdir), "--approval", "prompt", "delegate"],
            cwd=work, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        assert not child_target.exists(), "spawn_agent child unexpectedly inherited parent --write-dir!"


def main():
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    reqs: list = []
    script: list = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[],"models":[]}')

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            reqs.append(body)
            if script and script[0][0] == "spawn_check":
                target = script[0][1]
                tnames = {t["function"]["name"] for t in body.get("tools") or [] if isinstance(t, dict) and "function" in t}
                has_tool_res = any(m.get("role") == "tool" for m in body.get("messages") or [])
                if "edit_file" not in tnames and not has_tool_res:
                    payload = sse_call("sp1", "spawn_agent", {"agent_name": "developer", "prompt": f"write {target}"})
                elif "edit_file" in tnames and not has_tool_res:
                    payload = sse_call("ch1", "write_file", {"path": target, "content": "CHILD_BAD"})
                else:
                    payload = sse_text("CHILD_DONE")
            else:
                action = script.pop(0) if script else ("text", "DONE")
                payload = sse_call(f"tc_{len(reqs)}", action[1], action[2]) if action[0] == "call" else sse_text(action[1])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for mode in ("ask", "chat"):
            check_matrix(binary, mode, srv.server_port, script, reqs)
        check_spawn_agent_does_not_inherit_write_dir(binary, srv.server_port, script, reqs)
    finally:
        srv.shutdown()
    print("OK: Blood --write-dir policy verified for ask, chat --auto-send, --approval prompt, symlink/traversal/protected denials, and spawn_agent")


if __name__ == "__main__":
    main()
