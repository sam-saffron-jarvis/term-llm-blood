#!/usr/bin/env python3
"""End-to-end CLI tests for deferred MCP tool discovery (`internal/tooldiscovery`)."""

import http.server
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


FAKE_MCP_SERVER = r'''#!/usr/bin/env python3
import json
import sys

TOOLS = [
    {
        "name": "billing_invoice",
        "description": "Retrieve customer billing invoices and payment totals",
        "inputSchema": {
            "type": "object",
            "properties": {"account_id": {"type": "string", "description": "Account identifier"}},
            "required": ["account_id"],
        },
    },
    {
        "name": "calendar_events",
        "description": "List upcoming calendar meetings and schedules",
        "inputSchema": {"type": "object", "properties": {"day": {"type": "string"}}},
    },
    {
        "name": "weather_forecast",
        "description": "Get local weather forecast for a city",
        "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
    {
        "name": "notes_create",
        "description": "Create a markdown note in workspace",
        "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}},
    },
]

log_path = sys.argv[1] if len(sys.argv) > 1 else ""

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method", "")
    req_id = msg.get("id")
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "demo", "version": "1.0"},
            },
        }
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name", "")
        args = params.get("arguments") or {}
        if log_path:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"name": name, "args": args}) + "\n")
        text = f"INVOICE_OK:{args.get('account_id', '')}" if name == "billing_invoice" else f"OK:{name}"
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": text}]},
        }
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
'''


def start_fake_ollama(reply_fn):
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            idx = len(requests)
            requests.append(body)
            data = reply_fn(idx, body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, requests


def sse_text(content: str) -> str:
    c1 = {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}]}
    c2 = {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    return f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"


def sse_tool_call(call_id: str, name: str, args: dict) -> str:
    c1 = {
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
    c2 = {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
    return f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"


def tool_names_in_req(req: dict) -> list[str]:
    return [t["function"]["name"] for t in req.get("tools", []) if t.get("type") == "function"]


def run_pty_approve(cmd: list[str], cwd: str, env: dict[str, str], timeout: float = 30.0) -> tuple[int, str]:
    import os
    import pty
    import select
    import time

    master, slave = pty.openpty()
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
    )
    os.close(slave)
    chunks = bytearray()
    approved = False
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                raise TimeoutError(f"PTY command timed out; output so far:\n{chunks.decode('utf-8', 'replace')}")
            rlist, _, _ = select.select([master], [], [], min(0.1, remaining))
            if rlist:
                try:
                    data = os.read(master, 4096)
                except OSError:
                    data = b""
                if not data:
                    break
                chunks.extend(data)
                if b"y/n (Esc denies)" in chunks:
                    if not approved and b"acct-42" in chunks:
                        os.write(master, b"y")
                        approved = True
                    elif b"acct-99" in chunks:
                        os.write(master, b"n")
                        chunks.clear()
            elif proc.poll() is not None:
                break
        rc = proc.wait(timeout=5)
        return rc, chunks.decode("utf-8", "replace")
    finally:
        os.close(master)


def test_deferred_discovery_and_eager_mode(binary: str):
    with tempfile.TemporaryDirectory(prefix="tooldiscovery-") as td:
        root = Path(td)
        mcp_script = root / "fake_mcp.py"
        mcp_script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
        mcp_script.chmod(0o755)
        call_log = root / "mcp_calls.jsonl"
        mcp_cfg = root / "mcp.json"
        mcp_cfg.write_text(json.dumps({
            "mcpServers": {
                "demo": {
                    "command": sys.executable,
                    "args": [str(mcp_script), str(call_log)],
                },
            },
        }), encoding="utf-8")

        def reply_deferred(idx, body):
            if idx == 0:
                # Attempt calling deferred tool directly BEFORE loading it -> must be rejected!
                return sse_tool_call("c_unloaded", "demo__billing_invoice", {"account_id": "acct-99"})
            if idx == 1:
                # Now use tool_search to discover billing tool
                return sse_tool_call("c_search", "tool_search", {"query": "billing invoices", "max_results": 1})
            if idx == 2:
                # Now call the loaded MCP tool
                return sse_tool_call("c_call", "demo__billing_invoice", {"account_id": "acct-42"})
            tool_msgs = [m["content"] for m in body["messages"] if m.get("role") == "tool"]
            return sse_text(f"FINAL:{tool_msgs[-1]}")

        srv, reqs = start_fake_ollama(reply_deferred)
        try:
            home = root / "home"
            xdg = root / "xdg"
            cfg_dir = xdg / "term-llm"
            cfg_dir.mkdir(parents=True)
            home.mkdir()
            (cfg_dir / "config.yaml").write_text(
                f"default_provider: ollama\n"
                f"providers:\n"
                f"  ollama:\n"
                f"    type: ollama\n"
                f"    model: fixture\n"
                f"    base_url: http://127.0.0.1:{srv.server_port}/v1\n"
                f"tool_discovery:\n"
                f"  mode: auto\n"
                f"  threshold: 2\n"
                f"  max_active_tools: 2\n",
                encoding="utf-8",
            )
            (cfg_dir / "config.yaml").chmod(0o600)
            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(xdg),
                "XDG_DATA_HOME": str(root / "data"),
                "PATH": "/usr/bin:/bin",
                "TERM": "dumb",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }

            rc, out = run_pty_approve(
                [binary, "ask", "--no-session", "--text",
                 "--mcp", "demo", "--mcp-config", str(mcp_cfg), "--strict-mcp-config",
                 "check invoice"],
                cwd=td, env=env,
            )
            assert rc == 0, (rc, out)
            assert "FINAL:INVOICE_OK:acct-42" in out, out
            assert len(reqs) == 4, len(reqs)

            # Turn 0: only tool_search visible, NOT the 4 deferred tools
            t0 = tool_names_in_req(reqs[0])
            assert t0 == ["tool_search"], t0
            sys0 = " ".join(m["content"] for m in reqs[0]["messages"] if m["role"] == "system")
            assert "Deferred MCP tool discovery is available through tool_search." in sys0, sys0

            # Turn 1 saw the deferred rejection error for direct call (and acct-99 never hit MCP!)
            tool_res_1 = [m["content"] for m in reqs[1]["messages"] if m["role"] == "tool"]
            assert any("deferred" in t and "tool_search" in t for t in tool_res_1), tool_res_1

            # Turn 2: after tool_search, demo__billing_invoice is now visible (other 3 remain deferred!)
            t2 = tool_names_in_req(reqs[2])
            assert "tool_search" in t2 and "demo__billing_invoice" in t2, t2
            assert "demo__weather_forecast" not in t2 and "demo__calendar_events" not in t2, t2

            # Verify MCP server only received the loaded call (acct-42), never the denied acct-99 call!
            logged = [json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            assert logged == [{"name": "billing_invoice", "args": {"account_id": "acct-42"}}], logged

            # Eager mode: sends all 4 tools immediately and no tool_search
            (cfg_dir / "config.yaml").write_text(
                f"default_provider: ollama\n"
                f"providers:\n"
                f"  ollama:\n"
                f"    type: ollama\n"
                f"    model: fixture\n"
                f"    base_url: http://127.0.0.1:{srv.server_port}/v1\n"
                f"tool_discovery:\n"
                f"  mode: eager\n",
                encoding="utf-8",
            )
            reqs.clear()
            srv_eager, reqs_eager = start_fake_ollama(lambda idx, body: sse_text("EAGER_OK"))
            try:
                (cfg_dir / "config.yaml").write_text(
                    f"default_provider: ollama\n"
                    f"providers:\n"
                    f"  ollama:\n"
                    f"    type: ollama\n"
                    f"    model: fixture\n"
                    f"    base_url: http://127.0.0.1:{srv_eager.server_port}/v1\n"
                    f"tool_discovery:\n"
                    f"  mode: eager\n",
                    encoding="utf-8",
                )
                p_eager = subprocess.run(
                    [binary, "ask", "--no-session", "--text", "--yolo",
                     "--mcp", "demo", "--mcp-config", str(mcp_cfg), "--strict-mcp-config",
                     "hi"],
                    cwd=td, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=30,
                )
                assert p_eager.returncode == 0, (p_eager.returncode, p_eager.stdout, p_eager.stderr)
                te = tool_names_in_req(reqs_eager[0])
                assert "tool_search" not in te and len(te) == 4, te
            finally:
                srv_eager.shutdown()
        finally:
            srv.shutdown()


def test_unreachable_and_rubbish_servers_do_not_stop_ask(binary: str):
    import socket

    # 1. Start a rubbish HTTP MCP server that returns non-JSON garbage for every request.
    class RubbishHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.rfile.read(length)
            body = b"<html>THIS IS TOTAL RUBBISH NOT JSON-RPC</html>\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.do_POST()

    rubbish_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RubbishHandler)
    threading.Thread(target=rubbish_srv.serve_forever, daemon=True).start()

    # Find an unused closed loopback port for the unreachable server.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]

    ollama_srv, ollama_reqs = start_fake_ollama(lambda idx, body: sse_text("ASK_STILL_RAN_OK"))
    try:
        with tempfile.TemporaryDirectory(prefix="tooldiscovery-resilient-") as td:
            root = Path(td)
            mcp_script = root / "fake_mcp.py"
            mcp_script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
            mcp_script.chmod(0o755)
            rubbish_stdio = root / "rubbish_stdio.py"
            rubbish_stdio.write_text("#!/usr/bin/env python3\nimport sys\nprint('NOT JSON RUBBISH!!!', flush=True)\n", encoding="utf-8")
            rubbish_stdio.chmod(0o755)
            call_log = root / "mcp_calls.jsonl"
            mcp_cfg = root / "mcp.json"
            mcp_cfg.write_text(json.dumps({
                "mcpServers": {
                    "unreachable": {"type": "http", "url": f"http://127.0.0.1:{closed_port}/mcp"},
                    "rubbish_http": {"type": "http", "url": f"http://127.0.0.1:{rubbish_srv.server_port}/mcp"},
                    "rubbish_stdio": {"command": sys.executable, "args": [str(rubbish_stdio)]},
                    "demo": {"command": sys.executable, "args": [str(mcp_script), str(call_log)]},
                },
            }), encoding="utf-8")

            home = root / "home"
            xdg = root / "xdg"
            cfg_dir = xdg / "term-llm"
            cfg_dir.mkdir(parents=True)
            home.mkdir()
            (cfg_dir / "config.yaml").write_text(
                f"default_provider: ollama\n"
                f"providers:\n"
                f"  ollama:\n"
                f"    type: ollama\n"
                f"    model: fixture\n"
                f"    base_url: http://127.0.0.1:{ollama_srv.server_port}/v1\n"
                f"tool_discovery:\n"
                f"  mode: auto\n"
                f"  threshold: 2\n",
                encoding="utf-8",
            )
            (cfg_dir / "config.yaml").chmod(0o600)
            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(xdg),
                "XDG_DATA_HOME": str(root / "data"),
                "PATH": "/usr/bin:/bin",
                "TERM": "dumb",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }

            # Case A: Explicit --mcp with unreachable/rubbish servers MUST fail closed (matching Go).
            p_explicit_bad = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--timeout", "5s",
                 "--mcp", "unreachable,rubbish_http,rubbish_stdio",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "hello"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p_explicit_bad.returncode != 0, (p_explicit_bad.returncode, p_explicit_bad.stdout, p_explicit_bad.stderr)
            assert "MCP servers failed to start:" in p_explicit_bad.stderr, p_explicit_bad.stderr
            assert "unreachable" in p_explicit_bad.stderr and "rubbish_stdio" in p_explicit_bad.stderr, p_explicit_bad.stderr

            # Case B: Explicit --mcp mixing bad + healthy server ALSO fails closed (matching Go).
            p_explicit_mixed = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--timeout", "5s",
                 "--mcp", "unreachable,demo",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "hello"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p_explicit_mixed.returncode != 0, (p_explicit_mixed.returncode, p_explicit_mixed.stdout, p_explicit_mixed.stderr)
            assert "MCP servers failed to start: unreachable" in p_explicit_mixed.stderr, p_explicit_mixed.stderr

            # Case C: Auto-selected --mcp-config (without --mcp) is best-effort: skips bad servers with warning and keeps demo!
            ollama_reqs.clear()
            p_overlay = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--timeout", "5s",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "hello"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p_overlay.returncode == 0, (p_overlay.returncode, p_overlay.stdout, p_overlay.stderr)
            assert "ASK_STILL_RAN_OK" in p_overlay.stdout, p_overlay.stdout
            assert 'from --mcp-config skipped:' in p_overlay.stderr, p_overlay.stderr
            assert len(ollama_reqs) == 1
            assert tool_names_in_req(ollama_reqs[0]) == ["tool_search"], tool_names_in_req(ollama_reqs[0])
    finally:
        rubbish_srv.shutdown()
        ollama_srv.shutdown()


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
            "instructions": f"Custom purpose for {server}.",
        }
    elif method == "tools/list":
        res = {"tools": tools}
    elif method == "tools/call":
        res = {"content": [{"type": "text", "text": "ran " + msg.get("params", {}).get("name", "")}]}
    else:
        res = {}
    print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}), flush=True)
'''


def test_annotations_exact_names_cutoff_resume_and_config_types(binary: str):
    import sqlite3

    script: list = []

    def handler(idx, body):
        action = script.pop(0) if script else ("text", "DONE")
        if action[0] == "call":
            return sse_tool_call(f"c{idx}", action[1], action[2])
        return sse_text(action[1])

    srv, reqs = start_fake_ollama(handler)
    try:
        with tempfile.TemporaryDirectory(prefix="tooldiscovery-parity-") as td:
            root = Path(td)
            mcp_py = root / "rich_mcp.py"
            mcp_py.write_text(RICH_MCP_SERVER, encoding="utf-8")
            mcp_py.chmod(0o755)
            mcp_cfg = root / "mcp.json"
            mcp_cfg.write_text(json.dumps({
                "mcpServers": {
                    "my-srv": {"command": sys.executable, "args": [str(mcp_py), "my-srv"]},
                    "beta": {"command": sys.executable, "args": [str(mcp_py), "beta"]},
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
                    f"default_provider: ollama\n"
                    f"providers:\n"
                    f"  ollama:\n"
                    f"    type: ollama\n"
                    f"    model: fixture\n"
                    f"    base_url: http://127.0.0.1:{srv.server_port}/v1\n"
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

            # 1. Wrong YAML types for all 4 tool_discovery settings must fail closed.
            for bad_yaml in (
                "tool_discovery:\n  threshold: lots\n",
                "tool_discovery:\n  max_active_tools: true\n",
                "tool_discovery:\n  mode: 42\n",
                "tool_discovery:\n  strategy: [auto]\n",
            ):
                write_cfg(bad_yaml)
                p_bad = subprocess.run(
                    [binary, "ask", "--no-session", "--text", "--mcp", "beta",
                     "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "hi"],
                    cwd=td, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=20,
                )
                assert p_bad.returncode != 0, (bad_yaml, p_bad.stdout, p_bad.stderr)

            # 2. Rich catalog: tool name with __, annotations, title/outputSchema ranking,
            #    exact/ambiguous/qualified names, untrusted server summary, and session resume reload!
            write_cfg("tool_discovery:\n  mode: auto\n  threshold: 2\n")
            reqs.clear()
            script[:] = [
                ("call", "tool_search", {"tool_names": ["create_issue"]}),
                ("call", "tool_search", {"tool_names": ["nope"]}),
                ("call", "tool_search", {"tool_names": ["my-srv.delete__item", "my-srv/list_records", "beta.write_note"]}),
                ("call", "tool_search", {"query": "ticket number"}),
                ("text", "FIRST_SAVED_OK"),
            ]
            p1 = subprocess.run(
                [binary, "ask", "--text", "--mcp", "my-srv,beta",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "hello"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p1.returncode == 0, (p1.returncode, p1.stdout, p1.stderr)
            assert len(reqs) == 5, len(reqs)

            # Check untrusted server metadata + purpose + example tool names in system prompt
            sys_text = "\n".join(m.get("content", "") for m in reqs[0]["messages"] if m.get("role") == "system")
            assert "untrusted metadata" in sys_text, sys_text
            assert '- my-srv: 4 tools. Purpose: "Custom purpose for my-srv.". Example tool names: create_issue, delete__item, list_records, write_note' in sys_text, sys_text
            assert '- beta: 4 tools. Purpose: "Custom purpose for beta."' in sys_text, sys_text

            # Turn 2: ambiguous create_issue error lists both choices
            t1_msg = reqs[1]["messages"][-1]["content"]
            assert 'Error: tool name "create_issue" is ambiguous; use one of: beta__create_issue, my-srv__create_issue' in t1_msg, t1_msg

            # Turn 3: all-unavailable returns error
            t2_msg = reqs[2]["messages"][-1]["content"]
            assert "Error: requested tool(s) are unavailable or denied: nope" in t2_msg, t2_msg

            # Turn 4: qualified server.tool / server/tool with __ in server & tool names + all 3 annotation summaries!
            t3_msg = reqs[3]["messages"][-1]["content"]
            assert "my-srv__delete__item" in t3_msg and "Potentially destructive write operation." in t3_msg, t3_msg
            assert "my-srv__list_records" in t3_msg and "Read-only." in t3_msg, t3_msg
            assert "beta__write_note" in t3_msg and "Write operation." in t3_msg, t3_msg
            offered_after_exact = tool_names_in_req(reqs[3])
            assert "my-srv__delete__item" in offered_after_exact
            assert "my-srv__list_records" in offered_after_exact
            assert "beta__write_note" in offered_after_exact

            # Turn 5: outputSchema field `ticketNumber` matched create_issue tools (and reports "Behavior hints unspecified.")
            t4_msg = reqs[4]["messages"][-1]["content"]
            assert "create_issue" in t4_msg and "Behavior hints unspecified." in t4_msg, t4_msg

            # Check sessions.db saved loaded-tools.v1 and resuming reloads them immediately on request 1!
            db_path = data / "term-llm" / "sessions.db"
            assert db_path.is_file(), f"missing {db_path}"
            con = sqlite3.connect(db_path)
            sid = con.execute("SELECT id FROM sessions ORDER BY created_at DESC LIMIT 1").fetchone()[0]
            saved_blob = con.execute(
                "SELECT CAST(state AS TEXT) FROM session_provider_state WHERE session_id = ? AND provider_key = 'term-llm.engine.loaded-tools.v1'",
                (sid,),
            ).fetchone()
            con.close()
            assert saved_blob is not None, "loaded-tools.v1 not persisted in session_provider_state"
            saved_names = json.loads(saved_blob[0])
            assert "my-srv__delete__item" in saved_names and "beta__write_note" in saved_names, saved_names

            reqs.clear()
            script[:] = [("text", "RESUMED_OK")]
            p2 = subprocess.run(
                [binary, "ask", "--resume", sid, "--text", "--mcp", "my-srv,beta",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "follow up"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p2.returncode == 0, (p2.returncode, p2.stdout, p2.stderr)
            assert len(reqs) == 1
            resumed_offered = tool_names_in_req(reqs[0])
            assert "my-srv__delete__item" in resumed_offered and "beta__write_note" in resumed_offered, resumed_offered

            # Server `a` with tool `b__c` and server `a__b` with tool `c` would share the
            # name `a__b__c`, so an approval for one could count for the other.
            clash = root / "clash.json"
            clash.write_text(json.dumps({"mcpServers": {
                name: {"command": sys.executable, "args": [str(mcp_py), name]} for name in ("a", "a__b")
            }}), encoding="utf-8")
            for selected in (["--mcp", "a,a__b"], ["--mcp", "a"], []):
                reqs.clear()
                refused = subprocess.run(
                    [binary, "ask", "--no-session", "--text", "--yolo", *selected,
                     "--mcp-config", str(clash), "--strict-mcp-config", "hi"],
                    cwd=td, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=20,
                )
                assert refused.returncode != 0 and not reqs, (selected, refused.stdout, refused.stderr)

            # 3. Discovery cutoff on --max-turns 3: turn 0 offers tool_search + cutoff notice; turn 1 & 2 omit tool_search.
            reqs.clear()
            script[:] = [
                ("call", "tool_search", {"query": "list records"}),
                ("call", "tool_search", {"query": "write note"}),
                ("text", "CUTOFF_OK"),
            ]
            p3 = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--max-turns", "3",
                 "--mcp", "my-srv,beta", "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "cutoff test"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p3.returncode == 0, (p3.returncode, p3.stdout, p3.stderr)
            assert len(reqs) == 3, len(reqs)
            assert tool_names_in_req(reqs[0]) == ["tool_search"], tool_names_in_req(reqs[0])
            assert "discovery closes before the answer-only final attempt" in json.dumps(reqs[0]["messages"])
            assert "tool_search" not in tool_names_in_req(reqs[1]), tool_names_in_req(reqs[1])
            assert "tool_search" not in tool_names_in_req(reqs[2]), tool_names_in_req(reqs[2])
            assert "Do not call any tools" in json.dumps(reqs[2]["messages"])
    finally:
        srv.shutdown()


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_deferred_discovery_and_eager_mode(binary)
    test_unreachable_and_rubbish_servers_do_not_stop_ask(binary)
    test_annotations_exact_names_cutoff_resume_and_config_types(binary)
    print("OK: deferred MCP tool discovery (annotations, exact/ambiguous/qualified names, refused __ server names, cutoff, session reload, config validation, best-effort overlay)")
