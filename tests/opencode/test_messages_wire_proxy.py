"""Run with python3 -B tests/opencode/test_messages_wire_proxy.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, msg


def check(binary):
    with OC(binary) as f:
        # Keep the fixture's blocked direct base and add direct-only credentials and headers.
        config = f.config.read_text(encoding="utf-8")
        f.config.write_text(config.replace(
            "\nproxy:\n", "\n    headers:\n      X-Fixture-Direct: direct-only\nproxy:\n",
        ), encoding="utf-8")
        f.env["OPENCODE_API_KEY"] = "synthetic-a15-direct-key"
        f.turns = [msg("Synthetic Messages reply.")]
        result = f.run(
            "ask", "--text", "--no-spinner", "-p", "opencode-go:minimax-m3", "hello",
        )

        assert [(req["method"], req["path"]) for req in f.requests] == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/messages/v1/messages"),
        ], f.requests
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert result.stdout.strip() == "Synthetic Messages reply.", result.stdout

        discovery, post = f.requests
        headers = discovery["headers"]
        assert headers.get("authorization") == f"Bearer {f.token}", headers
        assert "x-api-key" not in headers and "x-fixture-direct" not in headers, headers
        headers = post["headers"]
        assert headers.get("x-api-key") == f.token and "authorization" not in headers, headers
        assert "x-fixture-direct" not in headers, headers
        assert headers.get("anthropic-version") == "2023-06-01", headers
        assert headers.get("x-opencode-client") == "term-llm", headers
        assert headers.get("x-opencode-session", "").strip(), headers

        body = post["body"]
        assert body.get("model") == "minimax-m3" and body.get("stream") is True, body
        assert {"thinking", "output_config"}.isdisjoint(body), body


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: OpenCode Go Messages uses proxy discovery and delegated Messages auth")
