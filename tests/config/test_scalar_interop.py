#!/usr/bin/env python3
"""Verify config set/get round trips and preserves bytes outside the scalar."""

import codecs
from pathlib import Path
import subprocess
import sys
import tempfile


def check(binary):
    binary = Path(binary)
    assert binary.is_absolute(), "pass the absolute path to term-llm"
    with tempfile.TemporaryDirectory(prefix="a51-interop-", dir="/tmp") as tmp:
        root = Path(tmp)
        home, xdg, scratch = (root / name for name in ("home", "xdg", "tmp"))
        for directory in (home, xdg, scratch):
            directory.mkdir(mode=0o700)
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "TMPDIR": str(scratch),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }

        def run(config, *args):
            result = subprocess.run(
                [binary, "--config", config, "config", *args],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=5,
            )
            assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
            return result.stdout

        def roundtrip(name, before, old, new, value):
            assert before.count(old) == 1
            config = root / name
            config.touch(mode=0o600)
            config.write_bytes(before)
            assert run(config, "set", "ask.model", value) == f"ask.model = {value}\n".encode()
            assert run(config, "get", "ask.model") == f"{value}\n".encode()
            after = config.read_bytes()
            expected = before.replace(old, new, 1)
            assert after == expected, (name, after, expected)

        roundtrip(
            "ordinary.yaml",
            b"# keep this comment\nask:\n  model: alpha-old # keep this too\n  max_turns: 7\n",
            b"alpha-old", b'"0012"', "0012",
        )
        # Both line and column offsets must map from libyaml marks to bytes.
        roundtrip(
            "bom.yaml",
            codecs.BOM_UTF8 + (
                '# Café 東京 🧪\r\n'
                'ask: {note: "é東京🧪", model: "offset-old", max_turns: 7} # keep\r\n'
                'other: ["雪", 0012]\r\n'
            ).encode("utf-8"),
            b'"offset-old"', b'"offset-new"', "offset-new",
        )


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: config scalar edits preserve unrelated bytes, including UTF-8 BOM and Unicode")
