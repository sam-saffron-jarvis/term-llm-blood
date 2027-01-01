#!/usr/bin/env python3
"""Exercise native MiniMax Chat Completions through a direct OpenCode Go URL.

Run: python3 -B tests/opencode/test_chat_wire_direct.py /absolute/path/to/term-llm
"""

from pathlib import Path
import sys

from opencode_fixture import OC, answer


WIRE_MODEL = "minimax-m4"
SELECTED = "minimax-m4-xhigh"
ENV_KEY = "synthetic-a13-opencode-direct-key"
CUSTOM_VALUE = "synthetic-a13-direct-header"
REPLY = "synthetic direct MiniMax reply"


def main(binary):
    with OC(binary) as f:
        f.config.write_text(
            "default_provider: opencode-go\n"
            "providers:\n"
            "  opencode-go:\n"
            "    type: opencode-go\n"
            f"    model: {WIRE_MODEL}\n"
            f'    base_url: "{f.url}/v1"\n'
            "    headers:\n"
            f"      X-Fixture-Direct: {CUSTOM_VALUE}\n",
            encoding="utf-8",
        )
        f.env["OPENCODE_API_KEY"] = ENV_KEY
        f.turns = [answer(REPLY)]
        result = f.run(
            "ask", "--text", "--no-spinner", "-p", f"opencode-go:{SELECTED}", "hello",
        )

        # No discovery, catalog lookup, retry, or proxy-mounted request.
        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [("POST", "/v1/chat/completions")], requests
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout.strip() == REPLY, result.stdout

        post, = f.posts
        headers = post["headers"]
        assert headers.get("authorization") == f"Bearer {ENV_KEY}", headers
        assert headers.get("x-fixture-direct") == CUSTOM_VALUE, headers
        assert headers.get("x-opencode-client") == "term-llm", headers
        assert headers.get("x-opencode-session", "").strip(), headers

        body = post["body"]
        assert isinstance(body, dict), body
        assert body.get("model") == WIRE_MODEL, body
        assert body.get("reasoning_effort") == "xhigh", body
        assert body.get("stream") is True, body

    print("OK: direct OpenCode Go MiniMax uses Chat Completions with env auth and attribution")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]))
