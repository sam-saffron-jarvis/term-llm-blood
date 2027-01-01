#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_haiku.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, msg


MODEL = "claude-haiku-5-5"


def check(binary):
    for suffix in ("", "-high"):
        with OC(binary) as f:
            f.turns = [msg("ok")]
            result = f.run(
                "ask", "--text", "--no-spinner", "--tools", "read_file",
                "-p", f"opencode-go:{MODEL}{suffix}", "hello",
            )
            assert result.returncode == 0, (suffix, result.stdout, result.stderr)
            assert result.stdout.strip() == "ok", (suffix, result.stdout)
            assert len(f.posts) == 1, f.requests
            (post,) = f.posts
            assert post["path"] == "/fixture/oc/messages/v1/messages", post
            body = post["body"]
            assert body["model"] == MODEL, body
            assert body["max_tokens"] == 128000, body
            assert body["thinking"] == {'type': 'adaptive', 'display': 'summarized', 'block_binding': {'prefix_mismatch_behavior': 'drop_block'}}, body
            if suffix:
                assert body["output_config"] == {"effort": "high"}, body
            else:
                assert "output_config" not in body, body
            assert [tool["name"] for tool in body["tools"]] == ["manage_workspace", "read_file"], body
            assert "tool_choice" not in body, body


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: Haiku uses adaptive thinking with or without effort and omits tool_choice")
