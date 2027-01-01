#!/usr/bin/env python3
"""Run with python3 -B tests/mcp/test_manage_url.py /absolute/path/to/term-llm."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


HOST = "127.0.0.1"
QUERY_MARKER = "a45-fixture-query-not-for-display"
FRAGMENT_MARKER = "a45-fixture-fragment-not-for-display"


def assert_no_connection(listener, operation):
    try:
        conn, _ = listener.accept()
    except BlockingIOError:
        return
    with conn:
        raise AssertionError(f"mcp {operation} opened a connection to the fixture")


def check(binary):
    with tempfile.TemporaryDirectory(prefix="a45-url-") as tmp, socket.socket() as listener:
        root = Path(tmp).resolve()
        env = {"PATH": os.defpath, "LC_ALL": "C"}
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "TMPDIR"):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        catalog = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "mcp.json"

        # A TCP connect remains queued even if the CLI immediately closes its end.
        # Nothing serves requests, and each post-command check is nonblocking.
        listener.bind((HOST, 0))
        listener.listen()
        listener.setblocking(False)
        authority = f"{HOST}:{listener.getsockname()[1]}"
        cases = (
            ("127-0-0-1", f"http://{authority}/%6Dcp?fixture={QUERY_MARKER}"),
            ("127-0-0-1-docs", f"https://{authority}/Doc%73%2Fv2/mcp#{FRAGMENT_MARKER}"),
        )

        def run(*args):
            result = subprocess.run(
                [str(binary), "mcp", *args], cwd=root, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8,
            )
            assert_no_connection(listener, args[0])
            assert result.returncode == 0, (args[0], result.returncode, result.stdout, result.stderr)
            for marker in (authority, QUERY_MARKER, FRAGMENT_MARKER):
                assert marker not in result.stdout + result.stderr, (args[0], "leaked URL material")
            return result.stdout.splitlines()

        expected = {}
        for name, url in cases:
            run("add", url)
            expected[name] = {"type": "http", "url": url}
            assert json.loads(catalog.read_text(encoding="utf-8"))["servers"] == expected
            assert run("status", name) == [
                name, "  transport: http", "  authentication: not checked (OAuth unsupported)",
            ]
        assert set(run("list")) == {f"{name} (http)" for name in expected}

        for name, _ in cases:
            run("remove", name)
            del expected[name]
            assert json.loads(catalog.read_text(encoding="utf-8"))["servers"] == expected
        assert run("status") == []


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: HTTP MCP catalog round trip preserved URLs without reaching the endpoint")
