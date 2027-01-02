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

            # Case A: Unreachable + rubbish HTTP + rubbish stdio alone -> ask still runs and exits 0!
            p_all_bad = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--timeout", "5s",
                 "--mcp", "unreachable,rubbish_http,rubbish_stdio",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "hello"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p_all_bad.returncode == 0, (p_all_bad.returncode, p_all_bad.stdout, p_all_bad.stderr)
            assert "ASK_STILL_RAN_OK" in p_all_bad.stdout, p_all_bad.stdout
            assert "warning: MCP server" in p_all_bad.stderr, p_all_bad.stderr

            # Case B: Unreachable + rubbish + healthy demo -> ask still runs AND offers tool_search for demo!
            ollama_reqs.clear()
            p_mixed = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--timeout", "5s",
                 "--mcp", "unreachable,rubbish_http,demo",
                 "--mcp-config", str(mcp_cfg), "--strict-mcp-config", "hello"],
                cwd=td, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
            assert p_mixed.returncode == 0, (p_mixed.returncode, p_mixed.stdout, p_mixed.stderr)
            assert "ASK_STILL_RAN_OK" in p_mixed.stdout, p_mixed.stdout
            assert len(ollama_reqs) == 1
            assert tool_names_in_req(ollama_reqs[0]) == ["tool_search"], tool_names_in_req(ollama_reqs[0])
    finally:
        rubbish_srv.shutdown()
        ollama_srv.shutdown()


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_deferred_discovery_and_eager_mode(binary)
    test_unreachable_and_rubbish_servers_do_not_stop_ask(binary)
    print("OK: deferred MCP tool discovery (tool_search, admission, denial before load, eager mode, resilient startup)")
