#!/usr/bin/env python3
"""Check mcp run --timeout bounds a stalled stdio server and cleans up.

Usage: python3 -B tests/mcp/test_mcp_timeout.py ./term-llm
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


CLI_LIMIT = 6.0
LOWER_BOUND = 0.6
UPPER_BOUND = 4.5
CLEANUP_LIMIT = 2.5
SECRET = "stall-secret-4c1f"
DIAGNOSTICS = (b"timeout", b"timed out", b"deadline", b"expired")

# A line-oriented MCP server that also leaves a child behind. The child proves
# cleanup terminates the server's whole process group, not just the leader.
SERVER_SCRIPT = r'''
import json
import os
import subprocess
import sys

mode, log_path, pid_path = sys.argv[1:4]
child = subprocess.Popen(
    ["sleep", "120"],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
with open(pid_path, "w") as handle:
    handle.write(f"{os.getpid()} {child.pid}\n")

def record(message):
    with open(log_path, "a") as handle:
        handle.write(json.dumps(message) + "\n")

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    message = json.loads(line)
    record(message)
    method = message.get("method")
    ident = message.get("id")
    if ident is None:
        continue
    if mode == "startup":
        continue
    if method == "initialize":
        offered = (message.get("params") or {}).get("protocolVersion", "2024-11-05")
        result = {
            "protocolVersion": offered,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "stall", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [{
                "name": "echo",
                "description": "Echo a value",
                "inputSchema": {
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                },
            }]
        }
    elif method == "tools/call" and mode == "fast":
        arguments = (message.get("params") or {}).get("arguments") or {}
        result = {
            "content": [{"type": "text", "text": str(arguments.get("value", ""))}],
            "isError": False,
        }
    else:
        # The "call" mode stalls here, after initialization and tools/list.
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}) + "\n")
    sys.stdout.flush()
'''


def process_alive(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    # A zombie has already terminated; its parent just has not reaped it yet.
    return stat.rsplit(")", 1)[-1].split()[0] != "Z"


def wait_for_pids(path, timeout=1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            parts = path.read_text().split()
            if len(parts) == 2:
                return [int(parts[0]), int(parts[1])]
        except (OSError, ValueError):
            pass
        time.sleep(0.02)
    return []


def wait_until_gone(pids, timeout=CLEANUP_LIMIT):
    end = time.monotonic() + timeout
    while True:
        alive = [pid for pid in pids if process_alive(pid)]
        if not alive or time.monotonic() >= end:
            return alive
        time.sleep(0.05)


def kill_pids(pids):
    for pid in pids:
        if pid > 0 and pid != os.getpid() and process_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def stop_process(proc):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.communicate(timeout=1)
    except Exception:
        pass


def request_methods(path):
    methods = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                methods.append(json.loads(line).get("method"))
            except ValueError:
                pass
    return methods


def run_case(binary, mode):
    with tempfile.TemporaryDirectory(prefix="mcp-timeout-") as temp:
        root = Path(temp).resolve()
        home = root / "home"
        xdg = root / "xdg"
        home.mkdir()
        (xdg / "term-llm").mkdir(parents=True)

        script = root / "stall_server.py"
        script.write_text(SERVER_SCRIPT)
        log = root / "requests.jsonl"
        pid_file = root / "pids.txt"
        config = {
            "servers": {
                "stall": {
                    "command": "python3",
                    "args": [str(script), mode, str(log), str(pid_file)],
                    "env": {"STALL_SECRET": SECRET},
                }
            }
        }
        (xdg / "term-llm" / "mcp.json").write_text(json.dumps(config))

        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        started = time.monotonic()
        proc = subprocess.Popen(
            [str(binary), "mcp", "run", "--timeout", "1s", "stall", "echo", "value=hello"],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            try:
                out, err = proc.communicate(timeout=CLI_LIMIT)
            except subprocess.TimeoutExpired:
                kill_pids(wait_for_pids(pid_file, 0.2))
                stop_process(proc)
                raise AssertionError(f"{mode}: mcp run did not exit within {CLI_LIMIT}s")
            elapsed = time.monotonic() - started

            pids = wait_for_pids(pid_file)
            try:
                if mode == "fast":
                    assert proc.returncode == 0, (mode, proc.returncode, out, err)
                    assert out.strip() == b"hello", (mode, out, err)
                    assert err == b"", (mode, err)
                    assert elapsed < UPPER_BOUND, (mode, elapsed, err)
                else:
                    assert proc.returncode > 0, (mode, proc.returncode, out, err)
                    assert out == b"", (mode, out, err)
                    assert LOWER_BOUND <= elapsed < UPPER_BOUND, (mode, elapsed, err)
                    diagnostic = err.lower()
                    assert any(term in diagnostic for term in DIAGNOSTICS), (mode, err)
                    for secret in (str(root), SECRET, str(script)):
                        assert secret.encode() not in err, (mode, secret, err)
                        assert secret.encode() not in out, (mode, secret, out)

                methods = request_methods(log)
                assert "initialize" in methods, (mode, methods, err)
                if mode == "call":
                    assert "tools/list" in methods, (mode, methods, err)
                    assert "tools/call" in methods, (mode, methods, err)
                elif mode == "fast":
                    assert "tools/call" in methods, (mode, methods, err)

                assert pids, (mode, "stalled server did not record PIDs", err)
                leftover = wait_until_gone(pids)
                assert not leftover, (mode, "server process group survived", leftover, pids, err)
            finally:
                kill_pids(pids)
        finally:
            if proc.poll() is None:
                stop_process(proc)


def main():
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    run_case(binary, "fast")
    run_case(binary, "startup")
    run_case(binary, "call")
    print("OK: mcp run --timeout 1s bounds stalled startup and calls and cleans up")


if __name__ == "__main__":
    main()
