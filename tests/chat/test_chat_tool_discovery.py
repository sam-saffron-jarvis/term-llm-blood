#!/usr/bin/env python3
"""Chat deferred MCP tool discovery: tool_search, annotations, exact/ambiguous/qualified
names, server names with __, unloaded deferral refusal, max-turns cutoff, config validation,
and session resume persistence (`loaded-tools.v1`).

Run: python3 -B tests/chat/test_chat_tool_discovery.py ./term-llm
"""

from __future__ import annotations

import http.server
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


RICH_MCP_SERVER = r'''#!/usr/bin/env python3
import json, sys
server = sys.argv[1]
tools = [
    {
        "name": "create_issue",
        "title": "Issue Creator",
        "description": f"Create an issue in {server}.",
        "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}},
        "outputSchema": {"type": "object", "properties": {"ticketNumber": {"type": "string"}}},
    },
    {
        "name": "delete__item",
        "description": f"Purge an item in {server}.",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
        "annotations": {"destructiveHint": True},
    },
    {
        "name": "list_records",
        "description": f"Read records from {server}.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "write_note",
        "description": f"Write a note in {server}.",
        "inputSchema": {"type": "object", "properties": {"body": {"type": "string"}}},
        "annotations": {"idempotentHint": True},
    },
]
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    mid = msg.get("id")
    if mid is None:
        continue
    method = msg.get("method", "")
    if method == "initialize":
        res = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": server, "version": "1.0"},
            "instructions": f"Chat purpose for {server}.",
        }
    elif method == "tools/list":
        res = {"tools": tools}
    elif method == "tools/call":
        res = {"content": [{"type": "text", "text": "ran " + msg.get("params", {}).get("name", "")}]}
    else:
        res = {}
    print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}), flush=True)
'''


def sse_text(text: str) -> bytes:
    chunks = [
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]},
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n"


def sse_tool_call(call_id: str, name: str, args: dict) -> bytes:
    chunks = [
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{
             "index": 0, "id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)},
         }]}, "finish_reason": None}]},
        {"id": "c", "object": "chat.completion.chunk", "model": "fixture",
         "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ]
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n"


def tool_names(req: dict) -> list[str]:
    return sorted(
        t["function"]["name"]
        for t in req.get("tools") or []
        if isinstance(t, dict) and "function" in t
        and t["function"]["name"] not in ("read_url", "web_search")
    )


def start_fake_server(script: list, reqs: list):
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
            action = script.pop(0) if script else ("text", "CHAT_OK")
            payload = sse_tool_call(f"tc_{len(reqs)}", action[1], action[2]) if action[0] == "call" else sse_text(action[1])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    reqs: list = []
    script: list = []
    srv = start_fake_server(script, reqs)
    try:
        with tempfile.TemporaryDirectory(prefix="chat-tooldiscovery-") as td:
            root = Path(td)
            mcp_py = root / "rich_mcp.py"
            mcp_py.write_text(RICH_MCP_SERVER, encoding="utf-8")
            mcp_py.chmod(0o755)
            mcp_cfg = root / "mcp.json"
            mcp_cfg.write_text(json.dumps({
                "mcpServers": {
                    "my__srv": {"command": sys.executable, "args": [str(mcp_py), "my__srv"]},
                    "beta": {"command": sys.executable, "args": [str(mcp_py), "beta"]},
                    "gone": {"command": "/no/such/mcp-binary"},
                }
            }), encoding="utf-8")

            home = root / "home"
            xdg = root / "xdg"
            data = root / "data"
            cfg_dir = xdg / "term-llm"
            cfg_dir.mkdir(parents=True)
            home.mkdir()
            data.mkdir()

            def write_cfg(td_block: str):
                p = cfg_dir / "config.yaml"
                p.write_text(
                    f"default_provider: o\n"
                    f"providers:\n"
                    f"  o:\n"
                    f"    type: openai_compatible\n"
                    f"    base_url: http://127.0.0.1:{srv.server_port}/v1\n"
                    f"    model: fixture\n"
                    f"    api_key: test-key\n"
                    f"{td_block}",
                    encoding="utf-8",
                )
                p.chmod(0o600)

            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(xdg),
                "XDG_DATA_HOME": str(data),
                "PATH": "/usr/bin:/bin",
                "TERM": "dumb",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }

            # 1. Invalid tool_discovery YAML type fails closed in chat.
            write_cfg("tool_discovery:\n  threshold: lots\n")
            p_bad_cfg = subprocess.run(
                [binary, "chat", "--no-session", "--text", "--mcp", "beta",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "--auto-send", "hi"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p_bad_cfg.returncode != 0, (p_bad_cfg.returncode, p_bad_cfg.stdout, p_bad_cfg.stderr)

            # 2. Explicit --mcp gone fails closed with Go error format.
            write_cfg("tool_discovery:\n  mode: auto\n  threshold: 2\n")
            p_gone = subprocess.run(
                [binary, "chat", "--no-session", "--text", "--mcp", "beta,gone",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "--auto-send", "hi"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p_gone.returncode != 0 and "MCP servers failed to start: gone" in p_gone.stderr, (
                p_gone.returncode, p_gone.stdout, p_gone.stderr
            )

            # 3. Deferred discovery in saved chat: unloaded refusal, ambiguous error, qualified load, annotations, persistence!
            reqs.clear()
            script[:] = [
                ("call", "my__srv__delete__item", {"id": "1"}),
                ("call", "tool_search", {"tool_names": ["create_issue"]}),
                ("call", "tool_search", {"tool_names": ["my__srv.delete__item", "beta/list_records"]}),
                ("text", "CHAT_FIRST_OK"),
            ]
            p1 = subprocess.run(
                [binary, "chat", "--text", "--tools", "none", "--mcp", "my__srv,beta",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "--auto-send", "start"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p1.returncode == 0, (p1.returncode, p1.stdout, p1.stderr)
            assert len(reqs) == 4, len(reqs)

            # Turn 0: only tool_search offered, untrusted server summary in system prompt
            assert tool_names(reqs[0]) == ["tool_search"], tool_names(reqs[0])
            sys_text = "\n".join(m.get("content", "") for m in reqs[0]["messages"] if m.get("role") == "system")
            assert "untrusted metadata" in sys_text, sys_text
            assert '- my__srv: 4 tools. Purpose: "Chat purpose for my__srv.". Example tool names: create_issue, delete__item, list_records, write_note' in sys_text, sys_text

            # Turn 1: unloaded deferred MCP tool refused
            assert "is deferred; call tool_search to load it first" in reqs[1]["messages"][-1]["content"], reqs[1]["messages"][-1]

            # Turn 2: ambiguous create_issue error lists choices
            amb_msg = reqs[2]["messages"][-1]["content"]
            assert 'Error: tool name "create_issue" is ambiguous; use one of: beta__create_issue, my__srv__create_issue' in amb_msg, amb_msg

            # Turn 3: qualified load reports annotations and exposes loaded tools
            load_msg = reqs[3]["messages"][-1]["content"]
            assert "Potentially destructive write operation." in load_msg and "Read-only." in load_msg, load_msg
            assert tool_names(reqs[3]) == ["beta__list_records", "my__srv__delete__item", "tool_search"], tool_names(reqs[3])

            # 4. Continuing the chat (`chat --resume <sid>`) reloads previously loaded tools immediately!
            db_path = data / "term-llm" / "sessions.db"
            con = sqlite3.connect(db_path)
            sid = con.execute("SELECT id FROM sessions ORDER BY created_at DESC LIMIT 1").fetchone()[0]
            row = con.execute(
                "SELECT CAST(state AS TEXT) FROM session_provider_state WHERE session_id = ? AND provider_key = 'term-llm.engine.loaded-tools.v1'",
                (sid,),
            ).fetchone()
            con.close()
            assert row is not None, "loaded-tools.v1 missing after chat turn"
            assert set(json.loads(row[0])) == {"my__srv__delete__item", "beta__list_records"}, row[0]

            reqs.clear()
            script[:] = [("text", "CHAT_RESUMED_OK")]
            p2 = subprocess.run(
                [binary, "chat", "--resume", sid, "--text", "--tools", "none", "--mcp", "my__srv,beta",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "--auto-send", "continue"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p2.returncode == 0, (p2.returncode, p2.stdout, p2.stderr)
            assert len(reqs) == 1
            assert tool_names(reqs[0]) == ["beta__list_records", "my__srv__delete__item", "tool_search"], tool_names(reqs[0])

            # 5. Discovery cutoff with --max-turns 3 in chat!
            reqs.clear()
            script[:] = [
                ("call", "tool_search", {"query": "list records"}),
                ("call", "tool_search", {"query": "write note"}),
                ("text", "CHAT_CUTOFF_OK"),
            ]
            p3 = subprocess.run(
                [binary, "chat", "--no-session", "--text", "--tools", "none", "--max-turns", "3",
                 "--mcp", "my__srv,beta", "--mcp-config", str(mcp_cfg), "--strict-mcp-config",
                 "--auto-send", "cutoff"],
                cwd=td, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            assert p3.returncode == 0, (p3.returncode, p3.stdout, p3.stderr)
            assert len(reqs) == 3, len(reqs)
            assert tool_names(reqs[0]) == ["tool_search"], tool_names(reqs[0])
            assert "discovery closes before the answer-only final attempt" in json.dumps(reqs[0]["messages"])
            assert "tool_search" not in tool_names(reqs[1]), tool_names(reqs[1])
            assert "tool_search" not in tool_names(reqs[2]), tool_names(reqs[2])
            assert "Do not call any tools" in json.dumps(reqs[2]["messages"])
    finally:
        srv.shutdown()
    print("OK: chat deferred MCP tool discovery (tool_search, annotations, __ server, cutoff, resume reload)")


if __name__ == "__main__":
    main()
