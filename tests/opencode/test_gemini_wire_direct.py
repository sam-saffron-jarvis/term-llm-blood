#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_direct.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, gem


def check(binary):
    key = "synthetic-a16-opencode-direct-key"
    custom = "synthetic-a16-direct-header"
    reply = "Synthetic direct Gemini reply."
    with OC(binary) as f:
        f.config.write_text(
            "default_provider: opencode-go\n"
            "providers:\n"
            "  opencode-go:\n"
            "    type: opencode-go\n"
            "    model: gemini-4-argon\n"
            f'    base_url: "{f.url}/v1"\n'
            "    headers:\n"
            f"      X-Fixture-Direct: {custom}\n",
            encoding="utf-8",
        )
        f.env["OPENCODE_API_KEY"] = key
        f.turns = [gem(reply)]
        result = f.run(
            "ask", "--text", "--no-spinner", "-p", "opencode-go:gemini-4-argon-low", "hello",
        )

        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [
            ("POST", "/v1/models/gemini-4-argon:streamGenerateContent?alt=sse"),
        ], (requests, result.stderr)
        assert result.returncode == 0, (result.returncode, result.stderr)
        assert result.stdout.strip() == reply, result.stdout

        (post,) = f.posts
        headers = post["headers"]
        assert headers.get("x-goog-api-key") == key, headers
        assert headers.get("authorization") == f"Bearer {key}", headers
        assert headers.get("x-opencode-client") == "term-llm", headers
        assert headers.get("x-opencode-session", "").strip(), headers
        assert headers.get("x-fixture-direct") == custom, headers


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: direct OpenCode Go Gemini uses the configured /v1 base and both auth headers")
