#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_direct.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, msg


def check(binary, suffix):
    key = "synthetic-a15-opencode-direct-key"
    reply = "Synthetic direct Messages reply."
    with OC(binary) as f:
        f.config.write_text(
            "default_provider: opencode-go\n"
            "providers:\n"
            "  opencode-go:\n"
            "    type: opencode-go\n"
            "    model: qwen4-max\n"
            f'    base_url: "{f.url}{suffix}"\n'
            "    headers:\n"
            "      X-Fixture-Direct: synthetic-a15-direct-header\n",
            encoding="utf-8",
        )
        f.env["OPENCODE_API_KEY"] = key
        f.turns = [msg(reply)]
        result = f.run("ask", "--text", "--no-spinner", "-p", "opencode-go:qwen4-max-low", "hello")

        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [("POST", "/v1/messages")], (suffix, requests, result.stderr)
        assert result.returncode == 0, (suffix, result.returncode, result.stdout, result.stderr)
        assert result.stdout.strip() == reply, result.stdout

        (post,) = f.posts
        headers = post["headers"]
        assert headers.get("x-api-key") == key, headers
        assert "authorization" not in headers, headers
        assert headers.get("anthropic-version") == "2023-06-01", headers
        assert headers.get("x-fixture-direct") == "synthetic-a15-direct-header", headers


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    for suffix in ("", "/v1/"):
        check(sys.argv[1], suffix)
    print("OK: direct OpenCode Go Messages normalizes both base URLs and uses API-key auth")
