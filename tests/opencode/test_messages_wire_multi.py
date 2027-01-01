#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_multi.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, mcall, msg


def check(binary):
    prompt = "Read first.txt and then second.txt."
    final = "Finished both reads."
    reads = [
        ("toolu_first", "first.txt", "First fixture line"),
        ("toolu_second", "second.txt", "Second fixture line"),
    ]
    with OC(binary) as f:
        f.turns = []
        history = [{"role": "user", "content": [{"type": "text", "text": prompt}]}]
        for ident, path, line in reads:
            (f.root / path).write_text(line + "\n", encoding="utf-8")
            args = {"path": path, "start_line": 1, "end_line": 1}
            f.turns.append(mcall("read_file", args, ident))
            history.extend([
                {"role": "assistant", "content": [{
                    "type": "tool_use", "id": ident, "name": "read_file", "input": args,
                }]},
                {"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": ident, "content": "1: " + line,
                }]},
            ])
        f.turns.append(msg(final))
        result = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:qwen4-max-low", prompt,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert [post["path"] for post in f.posts] == ["/fixture/oc/messages/v1/messages"] * 3, f.requests

        session = f.posts[0]["headers"].get("x-opencode-session", "")
        assert session.strip(), f.posts[0]["headers"]
        for index, post in enumerate(f.posts):
            headers = post["headers"]
            assert headers.get("x-opencode-client") == "term-llm", headers
            assert headers.get("x-opencode-session") == session, headers
            messages = post["body"]["messages"]
            assert messages == history[:1 + 2 * index], (index, messages)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: Messages replays each read_file pair once with stable attribution")
