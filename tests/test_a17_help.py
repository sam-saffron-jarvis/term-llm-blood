#!/usr/bin/env python3
"""A17 serve help discovers web options without echoing bearer credentials."""

from pathlib import Path
import re
import sys

from web_fixture import cli


WEB_FLAGS = (
    "--host", "--port", "--base-path", "--title", "--provider",
    "--no-search", "--token", "--auth", "--no-auth",
)
TOKEN = "a17-synthetic-help-token-7c94e2"


def help_text(binary, args):
    result = cli(binary, "serve", *args)
    output = result.stdout + "\n" + result.stderr
    assert TOKEN not in output, "serve help exposed the supplied bearer token"
    assert result.returncode == 0, (result.returncode, output)
    assert re.search(r"\bserve\b", output), output
    assert re.search(r"\bweb\b", output), output
    return output


def main(binary):
    help_text(binary, ("--help",))
    for args in (
        ("web", "--help"),
        ("web", "--token", TOKEN, "--help"),
        ("--platform=web", f"--token={TOKEN}", "-h"),
    ):
        output = help_text(binary, args)
        for flag in WEB_FLAGS:
            assert re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", output), (flag, output)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(sys.argv[1])
    print("OK: A17 serve help discovers web flags and does not echo bearer tokens")
