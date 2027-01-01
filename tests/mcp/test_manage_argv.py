#!/usr/bin/env python3
"""Exact stdio registration argv: python3 -B tests/mcp/test_manage_argv.py ./term-llm."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def check(binary):
    with tempfile.TemporaryDirectory(prefix="term-llm-a45-argv-") as tmp:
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
        marker = root / "SERVER-STARTED"
        sentinel = root / "sentinel test.py"
        sentinel.write_text(
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('started', encoding='utf-8')\n",
            encoding="utf-8",
        )
        sentinel.chmod(0o700)
        catalog = xdg / "term-llm" / "mcp.json"

        def add(name, executable, args):
            result = subprocess.run(
                [str(binary), "mcp", "add", name, "--", executable, *args],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
            assert not marker.exists(), "mcp add executed the registered command"
            assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
            assert catalog.is_file(), "successful mcp add did not write the isolated catalog"
            return json.loads(catalog.read_text(encoding="utf-8"))["servers"]

        argv = [
            "",
            "  leading",
            "trailing  ",
            "  both  ",
            "  ",
            "--help",
            "--timeout",
            "not-a-duration",
            "--flag=value",
            "--",
            "-x",
            "literal 'single' and \"double\" quotes",
            "雪・café・🙂",
            "",
        ]
        expected = {"verbatim": {"command": str(sentinel), "args": argv}}
        stored = add("verbatim", str(sentinel), argv)
        assert stored == expected, stored

        # Nonblank commands are stored literally even if they are not executable paths.
        padded = f"  {sentinel}  "
        expected["padded"] = {"command": padded}
        stored = add("padded", padded, [])
        assert stored == expected, stored


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} /path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
