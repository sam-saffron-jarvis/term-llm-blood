"""Run with python3 -B tests/opencode/test_gemini_wire_proxy.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, gem


def check(binary):
    with OC(binary) as f:
        config = f.config.read_text(encoding="utf-8")
        f.config.write_text(config.replace(
            "\nproxy:\n", "\n    headers:\n      X-Fixture-Direct: direct-only\nproxy:\n",
        ), encoding="utf-8")
        f.env["OPENCODE_API_KEY"] = "synthetic-a16-direct-key"
        f.turns = [gem("Synthetic Gemini reply.")]
        result = f.run(
            "ask", "--text", "--no-spinner", "-p", "opencode-go:gemini-4-argon-low", "hello",
        )

        assert [(req["method"], req["path"]) for req in f.requests] == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"),
        ], f.requests
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert result.stdout.strip() == "Synthetic Gemini reply.", result.stdout

        discovery, post = f.requests
        headers = discovery["headers"]
        assert headers.get("authorization") == f"Bearer {f.token}", headers
        assert {"x-api-key", "x-goog-api-key", "x-fixture-direct"}.isdisjoint(headers), headers

        headers = post["headers"]
        assert headers.get("authorization") == f"Bearer {f.token}", headers
        assert headers.get("x-goog-api-key") == f.token, headers
        assert {"x-api-key", "x-fixture-direct"}.isdisjoint(headers), headers
        assert headers.get("x-opencode-client") == "term-llm", headers
        assert headers.get("x-opencode-session", "").strip(), headers


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: OpenCode Go Gemini uses bearer discovery and delegated Gemini auth")
