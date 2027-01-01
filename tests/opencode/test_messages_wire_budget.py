#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_messages_wire_budget.py /absolute/path/to/term-llm."""

import sys
from pathlib import Path

from opencode_fixture import OC, msg


MODEL = "qwen3.7-plus"
PATH = "/fixture/oc/messages/v1/messages"


def check(binary):
    with OC(binary) as f:
        for suffix, budget in (("-high", 16000), ("-max", 31999), ("", None)):
            selector = MODEL + suffix
            f.turns = [msg("ok")]
            before = len(f.posts)
            result = f.run(
                "ask", "--text", "--no-spinner", "--tools", "read_file",
                "-p", f"opencode-go:{selector}", "hello",
            )
            assert result.returncode == 0, (selector, result.stdout, result.stderr)
            assert result.stdout.strip() == "ok", (selector, result.stdout, result.stderr)
            posts = f.posts[before:]
            assert len(posts) == 1 and posts[0]["path"] == PATH, (selector, f.requests)
            body = posts[0]["body"]
            assert body.get("model") == MODEL, (selector, body)
            assert body.get("max_tokens") == 32000, (selector, body)
            assert any(tool.get("name") == "read_file" for tool in body.get("tools", [])), (
                selector, body,
            )
            assert "output_config" not in body, (selector, body)
            if budget is None:
                assert "thinking" not in body, body
                assert body.get("tool_choice", {}).get("type") == "auto", body
            else:
                assert body.get("thinking") == {"type": "enabled", "budget_tokens": budget}, (
                    selector, body,
                )
                assert "tool_choice" not in body, (selector, body)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: qwen3.7-plus Messages budgets and plain control")
