#!/usr/bin/env python3
"""Direct OpenCode Go base_url auth, headers and secret redaction.

Run: python3 -B tests/opencode/test_opencode_direct.py /absolute/path/to/term-llm

Replaces the fixture config with a loopback direct provider (no proxy), then
checks /v1/chat/completions --text requests, configured API key and
OPENCODE_API_KEY fallback, attribution headers, and that neither credentials
nor private error bodies appear in output or requests outside the fixture.
"""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, answer


ASK = (
    "ask", "--text", "--no-spinner", "-p",
    "opencode-go:deepseek-v4.1-flash-max", "hello",
)
WIRE_MODEL = "deepseek-v4.1-flash"
DIRECT_KEY = "fixture-a12-direct-key-0123456789"
ENV_KEY = "fixture-a12-env-key-0123456789"


def write_direct_config(f, *, api_key=None):
    lines = [
        "default_provider: opencode-go",
        "providers:",
        "  opencode-go:",
        "    type: opencode-go",
        f"    model: {WIRE_MODEL}",
        f'    base_url: "{f.url}/v1"',
    ]
    if api_key is not None:
        lines.append(f'    api_key: "{api_key}"')
    f.config.write_text("\n".join(lines) + "\n", encoding="utf-8")


def assert_not_exposed(result, *secrets):
    for stream, output in (("stdout", result.stdout), ("stderr", result.stderr)):
        for secret in secrets:
            assert secret not in output, (stream, "secret leaked")


def check_direct(f, result, key, reply):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stdout.strip() == reply, result.stdout

    requests = [(item["method"], item["path"]) for item in f.requests]
    assert requests == [("POST", "/v1/chat/completions")], requests
    post, = f.posts
    headers = post["headers"]
    assert headers.get("authorization") == f"Bearer {key}", headers
    assert headers.get("x-opencode-client") == "term-llm", headers
    session = headers.get("x-opencode-session")
    assert isinstance(session, str) and session.strip(), headers

    encoded_headers = json.dumps(headers)
    for secret in (DIRECT_KEY, ENV_KEY, f.token):
        assert secret not in encoded_headers or secret == key, headers

    body = post["body"]
    assert isinstance(body, dict), post
    assert body.get("model") == WIRE_MODEL, body
    assert body.get("reasoning_effort") == "max", body
    assert body.get("stream") is True, body

    encoded_body = json.dumps(body)
    for secret in (DIRECT_KEY, ENV_KEY, f.token):
        assert secret not in encoded_body, "secret sent in request body"
    assert_not_exposed(result, DIRECT_KEY, ENV_KEY, f.token)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])

    with OC(binary) as f:
        write_direct_config(f, api_key=DIRECT_KEY)
        f.env["OPENCODE_API_KEY"] = ENV_KEY
        f.turns = [answer("direct key reply")]
        result = f.run(*ASK)
        check_direct(f, result, DIRECT_KEY, "direct key reply")

    with OC(binary) as f:
        write_direct_config(f)
        f.env["OPENCODE_API_KEY"] = ENV_KEY
        f.turns = [answer("env key reply")]
        result = f.run(*ASK)
        check_direct(f, result, ENV_KEY, "env key reply")

    with OC(binary) as f:
        write_direct_config(f, api_key=DIRECT_KEY)
        marker = "fixture-a12-direct-error-body"
        body = json.dumps(
            {"error": {"message": f"{marker} {DIRECT_KEY} {f.token}"}},
        )
        f.turns = [(401, "application/json", body.encode("utf-8"))]
        result = f.run(*ASK)
        assert result.returncode != 0, (result.returncode, result.stdout, result.stderr)
        assert_not_exposed(result, marker, DIRECT_KEY, ENV_KEY, f.token)
        requests = [(item["method"], item["path"]) for item in f.requests]
        assert requests == [("POST", "/v1/chat/completions")], requests
        assert len(f.posts) == 1, f.posts

    print("OK: OpenCode Go direct base_url uses configured/env keys without leaks")


if __name__ == "__main__":
    main()
