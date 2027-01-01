#!/usr/bin/env python3
"""Exercise the public config editor's inclusive 1 MiB input and output cap."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


LIMIT = 1024 * 1024
KEY = "ask.model"
OLD = b'model: "x"'
NEW = b'model: "xy"'
CANARY = b"A51_SYNTHETIC_UNRELATED_VALUE"


def fixture(size):
    head = b"ask:\n  " + OLD + b"\nproviders:\n  fixture:\n    api_key: " + CANARY + b"\n"
    comment = b"# unrelated padding " + b"p" * 80 + b"\n"
    lines, remainder = divmod(size - len(head), len(comment))
    tail = b"#" + b" " * (remainder - 2) + b"\n" if remainder >= 2 else b"\n" * remainder
    return head + comment * lines + tail


def check(binary):
    with TemporaryDirectory(prefix="a51-bounds-", dir="/tmp") as temp:
        root = Path(temp)
        home, xdg, tmp = (root / name for name in ("home", "xdg", "tmp"))
        for directory in (home, xdg, tmp):
            directory.mkdir(mode=0o700)
        config = root / "a51-synthetic-config.yaml"
        env = {
            "HOME": str(home), "XDG_CONFIG_HOME": str(xdg), "TMPDIR": str(tmp),
            "PATH": "/usr/bin:/bin", "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }

        def cli(*args):
            return subprocess.run(
                [str(binary), "--config", str(config), "config", *args],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                timeout=5,
            )

        def succeeds(expected, *args):
            result = cli(*args)
            assert result.returncode == 0, (args, result.returncode, result.stderr[:256])
            assert result.stdout == expected, (args, result.stdout[:256])
            assert result.stderr == b"", (args, result.stderr[:256])

        def rejects_unchanged(original, *args):
            before = config.stat()
            result = cli(*args)
            assert result.returncode > 0, (args, result.returncode)
            assert not result.stdout, (args, "unexpected stdout")
            assert result.stderr.strip(), (args, "missing error")
            assert CANARY not in result.stderr, (args, "unrelated value disclosed")
            assert bytes(config) not in result.stderr, (args, "config path disclosed")
            after = config.stat()
            assert (after.st_dev, after.st_ino, after.st_mode, after.st_mtime_ns) == (
                before.st_dev, before.st_ino, before.st_mode, before.st_mtime_ns,
            ), (args, "rejected operation modified the file")
            assert config.read_bytes() == original, (args, "config bytes changed")

        near = fixture(LIMIT - 1)
        at_limit = near.replace(OLD, NEW, 1)
        assert len(near) == LIMIT - 1 and len(at_limit) == LIMIT
        config.write_bytes(near)
        config.chmod(0o600)
        succeeds(b"x\n", "get", KEY)
        succeeds(b"ask.model = xy\n", "set", KEY, "xy")
        assert config.read_bytes() == at_limit, "expected exactly 1 MiB after a valid edit"
        succeeds(b"xy\n", "get", KEY)

        # Input is legal, but the same in-place scalar edit would grow it by one byte.
        rejects_unchanged(at_limit, "set", KEY, "xyz")
        succeeds(b"ask.model = x\n", "set", KEY, "x")
        assert config.read_bytes() == near, "shrinking a 1 MiB config must work"

        # A valid YAML prefix at exactly 1 MiB must not be silently clipped.
        # Shrinking the oversize file would fit, but input itself is still illegal.
        oversized = at_limit + b"\n"
        assert len(oversized) == LIMIT + 1
        config.write_bytes(oversized)
        rejects_unchanged(oversized, "get", KEY)
        rejects_unchanged(oversized, "set", KEY, "x")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
