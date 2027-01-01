#!/usr/bin/env python3
"""A45/g23: register, inspect and remove a local MCP server without launching it."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


NAME = "a45-stdio-fixture"


def contains_server(output):
    # Go prints an indented name, while Blood appends the transport on its row.
    return any(line.split(maxsplit=1)[:1] == [NAME] for line in output.splitlines())


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a45-mcp-") as tmp:
        root = Path(tmp).resolve()
        cwd = root / "workspace"
        cwd.mkdir(mode=0o700)
        env = {
            "PATH": os.defpath,
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key, name in {
            "HOME": "home",
            "XDG_CONFIG_HOME": "config",
            "XDG_CACHE_HOME": "cache",
            "XDG_DATA_HOME": "data",
            "XDG_STATE_HOME": "state",
            "XDG_RUNTIME_DIR": "runtime",
            "XDG_CONFIG_DIRS": "config-dirs",
            "XDG_DATA_DIRS": "data-dirs",
            "TMPDIR": "tmp",
        }.items():
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)

        config_dir = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        config_dir.mkdir(mode=0o700)
        (config_dir / "config.yaml").write_text("{}\n", encoding="utf-8")
        catalog = config_dir / "mcp.json"
        sentinel = cwd / "sentinel.py"
        marker = cwd / "launched"
        sentinel.write_text(
            'from pathlib import Path\n'
            'Path(__file__).with_name("launched").touch()\n',
            encoding="utf-8",
        )
        command = str(Path(sys.executable).absolute())
        command_args = ["-B", str(sentinel), "", "--"]

        def invoke(*args):
            return subprocess.run(
                [str(exe), "mcp", *args], cwd=cwd, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                timeout=15,
            )

        def require_success(result, op):
            assert result.returncode == 0, (
                op, result.returncode, result.stdout, result.stderr,
            )
            assert not marker.exists(), f"mcp {op} launched the configured command"
            return result.stdout

        added = invoke("add", NAME, "--", command, *command_args)
        require_success(added, "add")
        registered = json.loads(catalog.read_text(encoding="utf-8"))["servers"]
        assert registered[NAME] == {"command": command, "args": command_args}, registered

        status = require_success(invoke("status", NAME), "status")
        assert [line.strip() for line in status.splitlines() if line.strip()] == [
            NAME, "transport: stdio", "authentication: not needed",
        ], status
        before = require_success(invoke("list"), "list")
        assert contains_server(before), before

        require_success(invoke("remove", NAME), "remove")
        after = require_success(invoke("list"), "list after remove")
        assert not contains_server(after), after
        remaining = json.loads(catalog.read_text(encoding="utf-8"))["servers"]
        assert NAME not in remaining, remaining


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_manage_journey.py /absolute/executable")
    journey(Path(sys.argv[1]))
    print("OK: local MCP register, offline status, list and remove")
