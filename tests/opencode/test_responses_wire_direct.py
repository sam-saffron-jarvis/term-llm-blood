#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_direct.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, resp


def check(binary, custom_header):
    key = "synthetic-a14-opencode-direct-key"
    reply = "Synthetic direct Responses reply."
    with OC(binary) as f:
        config = (
            "default_provider: opencode-go\n"
            "providers:\n"
            "  opencode-go:\n"
            "    type: opencode-go\n"
            "    model: gpt-6-luna\n"
            f'    base_url: "{f.url}/v1"\n'
        )
        if custom_header is not None:
            config += f"    headers:\n      X-Fixture-Direct: {custom_header}\n"
        f.config.write_text(config, encoding="utf-8")
        f.env["OPENCODE_API_KEY"] = key
        f.turns = [resp(reply)]
        result = f.run(
            "ask", "--text", "--no-spinner", "-p", "opencode-go:gpt-6-luna-low", "hello",
        )

        # Only the direct endpoint should be used, without proxy or catalog discovery.
        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [("POST", "/v1/responses")], requests
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout.strip() == reply, result.stdout

        (post,) = f.posts
        headers = post["headers"]
        assert headers["session_id"] == headers["x-opencode-session"]
        assert headers.get("authorization") == f"Bearer {key}", headers
        assert headers.get("x-opencode-client") == "term-llm", headers
        assert headers.get("x-opencode-session", "").strip(), headers
        assert headers.get("x-fixture-direct") == custom_header, headers

        body = post["body"]
        assert body.get("model") == "gpt-6-luna", body
        assert body.get("reasoning") == {"effort": "low", "summary": "auto"}, body
        assert body.get("stream") is True and "input" in body and "messages" not in body, body


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    for header in (None, "synthetic-a14-direct-header"):
        check(sys.argv[1], header)
    print("OK: direct OpenCode Go Responses uses env auth and session attribution without a proxy")
