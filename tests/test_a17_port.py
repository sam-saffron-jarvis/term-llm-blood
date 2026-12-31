#!/usr/bin/env python3
"""A17 rejects malformed and out-of-range ports before serving web."""

from pathlib import Path
import sys

from web_fixture import cli


def main(binary):
    for port in ("", "0", "-1", "65536", "1.5", "0x1f90", "abc", "18446744073709559696"):
        for args in (("--port", port), (f"--port={port}",)):
            result = cli(binary, "serve", "web", "--no-auth", *args)
            assert result.returncode > 0, (args, result.returncode, result.stdout, result.stderr)

    result = cli(binary, "serve", "web", "--no-auth", "--port")
    assert result.returncode > 0, ("missing port", result.returncode, result.stdout, result.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(sys.argv[1])
    print("OK: A17 rejects invalid web ports")
