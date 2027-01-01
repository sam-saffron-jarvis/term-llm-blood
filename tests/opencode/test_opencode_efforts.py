#!/usr/bin/env python3
"""OpenCode Go DeepSeek selector effort mapping on the Chat Completions wire.

Usage: python3 -B /path/to/test_opencode_efforts.py /absolute/path/to/term-llm
"""

import sys

from opencode_fixture import OC, answer


CASES = (
    ("deepseek-v4.1-flash", "deepseek-v4.1-flash", None),
    ("deepseek-v4.1-flash-max", "deepseek-v4.1-flash", "max"),
    ("deepseek-v4.1-flash-high", "deepseek-v4.1-flash", "high"),
    ("deepseek-v4.1-flash-fast-max", "deepseek-v4.1-flash-fast", "max"),
    ("deepseek-v4-pro", "deepseek-v4-pro", None),
)
CHAT_PATH = "/fixture/oc/chat/completions"


def main(binary):
    with OC(binary) as f:
        for index, (selected, wire_model, effort) in enumerate(CASES):
            reply = f"effort answer {index}"
            f.turns.append(answer(reply))
            before = len(f.posts)
            # The user text is the exact model name and must survive verbatim.
            result = f.run(
                "ask",
                "--text",
                "--no-spinner",
                "-p",
                f"opencode-go:{selected}",
                selected,
            )
            assert result.returncode == 0, (
                selected,
                result.returncode,
                result.stdout,
                result.stderr,
            )
            assert result.stdout.strip() == reply, (
                selected,
                result.stdout,
                result.stderr,
            )
            posts = f.posts[before:]
            assert len(posts) == 1, (selected, len(posts), posts)
            post = posts[0]
            assert post["method"] == "POST", (selected, post)
            assert post["path"] == CHAT_PATH, (selected, post["path"])
            body = post["body"]
            assert isinstance(body, dict), (selected, body)
            assert body.get("model") == wire_model, (
                selected,
                body.get("model"),
                body,
            )
            if effort is None:
                assert "reasoning_effort" not in body, (
                    selected,
                    body.get("reasoning_effort"),
                    body,
                )
            else:
                assert body.get("reasoning_effort") == effort, (
                    selected,
                    body.get("reasoning_effort"),
                    body,
                )
            messages = body.get("messages")
            assert isinstance(messages, list), (selected, messages)
            users = [
                message.get("content")
                for message in messages
                if isinstance(message, dict) and message.get("role") == "user"
            ]
            assert users and users[-1] == selected, (selected, users)

        assert len(f.posts) == len(CASES), (len(f.posts), f.posts)

    print("OK: OpenCode Go DeepSeek selectors map model and reasoning_effort exactly")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(
            f"usage: {sys.argv[0]} /absolute/path/to/term-llm"
        )
    main(sys.argv[1])
