#!/usr/bin/env python3
"""Offline MCP status boundary: python3 -B tests/mcp/test_manage_status.py ./term-llm."""

import json
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile


def check(binary):
    with tempfile.TemporaryDirectory(prefix="term-llm-a45-status-") as tmp:
        root = Path(tmp)
        home = root / "home"
        xdg = root / "xdg"
        home.mkdir()
        xdg.mkdir()
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "TMPDIR": str(root),
            "PATH": "/usr/bin:/bin",
        }
        catalog = xdg / "term-llm" / "mcp.json"
        launched = root / "SERVER-STARTED"
        executable = root / "PRIVATE-COMMAND-MARKER.py"
        executable.write_text(
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            f"Path({str(launched)!r}).touch()\n",
            encoding="utf-8",
        )
        executable.chmod(0o700)

        def snapshot():
            # Exclude atime: a legitimate catalog read can update it.
            paths = sorted(p.relative_to(root) for p in root.rglob("*"))
            st = catalog.stat() if catalog.exists() else None
            return paths, None if st is None else (
                st.st_ino, st.st_mode, st.st_mtime_ns, st.st_ctime_ns, catalog.read_bytes()
            )

        def status(*args, expected=None):
            before = snapshot()
            result = subprocess.run(
                [str(binary), "mcp", "status", *args],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
            assert not launched.exists(), "status executed a configured command"
            assert snapshot() == before, "status changed the isolated filesystem/catalog"
            assert b"PRIVATE-" not in result.stdout + result.stderr, "status leaked fixture data"
            if expected is None:
                assert result.returncode != 0, result
                assert result.stdout == b"", result
                assert b"unknown MCP server" in result.stderr, result
            else:
                assert result.returncode == 0, result
                assert result.stderr == b"", result
                assert result.stdout == expected.encode("ascii"), result

        status(expected="")
        status("missing")
        assert not catalog.parent.exists(), "status created a config directory for a missing catalog"

        catalog.parent.mkdir(mode=0o700)
        catalog.write_text('{"servers": {}}\n', encoding="utf-8")
        status(expected="")
        status("missing")

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            url = f"http://127.0.0.1:{listener.getsockname()[1]}/PRIVATE-URL-MARKER"
            servers = {
                "zeta": {
                    "type": "http", "url": url,
                    "oauth": {"disabled": True, "client_id": "PRIVATE-OAUTH-ID-MARKER"},
                },
                "remote": {
                    "url": url,
                    "headers": {"X-Authorization": "PRIVATE-NONAUTH-HEADER-MARKER"},
                    "oauth": {
                        "disabled": False,
                        "client_secret_env": "PRIVATE-OAUTH-ENV-MARKER",
                        "client_secret": "PRIVATE-OAUTH-SECRET-MARKER",
                        "scopes": ["PRIVATE-OAUTH-SCOPE-MARKER"],
                    },
                },
                "alpha": {
                    "type": "http", "url": url,
                    "headers": {"aUtHoRiZaTiOn": "Bearer PRIVATE-HEADER-MARKER"},
                },
                "Alpha": {
                    "command": str(executable),
                    "args": ["PRIVATE-ARGV-MARKER"],
                    "env": {"PRIVATE-ENV-NAME-MARKER": "PRIVATE-ENV-VALUE-MARKER"},
                },
            }
            catalog.write_text(json.dumps({"servers": servers}, indent=2) + "\n", encoding="utf-8")
            rows = [
                "Alpha\n  transport: stdio\n  authentication: not needed\n",
                "alpha\n  transport: http\n  authentication: not needed\n",
                "remote\n  transport: http\n  authentication: not checked (OAuth unsupported)\n",
                "zeta\n  transport: http\n  authentication: not needed\n",
            ]
            status(expected="\n".join(rows))
            for row in rows:
                status(row.splitlines()[0], expected=row)
            status("ALPHA")  # Matching is exact even when two names differ only by case.
            status("rem")  # A prefix is not a name.
            assert not select.select([listener], [], [], 0)[0], "status connected to a configured server"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} /path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
