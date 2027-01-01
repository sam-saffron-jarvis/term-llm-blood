#!/usr/bin/env python3
"""Check native Messages preserves CLI prompt text after JSON encoding."""

import sys

from opencode_fixture import OC, msg


def check(binary):
    system = 'Policy 雪: {"path":"C:\\\\temp","note":"say \\"hi\\""}\nKeep the quotes.'
    prompt = 'Read {"message":"café 🚀 \\"hello\\"","unicode":"\\u96ea"}\nThen reply.'
    with OC(binary) as f:
        f.turns = [msg("ok")]
        result = f.run(
            "ask", "--text", "--no-spinner", "-m", system,
            "-p", "opencode-go:qwen4-max-low", prompt,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout.strip() == "ok", (result.stdout, result.stderr)
        assert [post["path"] for post in f.posts] == ["/fixture/oc/messages/v1/messages"], f.requests
        body = f.posts[0]["body"]
        assert body["system"] == [{"type": "text", "text": system}], body
        assert body["messages"] == [
            {"role": "user", "content": [{"type": "text", "text": prompt}]},
        ], body
        chat_fields = {
            "stream_options", "reasoning_effort", "parallel_tool_calls",
            "chat_template_kwargs", "thinking_token_budget", "parse_reasoning",
            "include_reasoning", "venice_parameters", "prompt_cache_key",
        }
        assert chat_fields.isdisjoint(body), body


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: Messages preserves escaped system and user prompt text")
