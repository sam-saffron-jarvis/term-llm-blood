#!/usr/bin/env python3
"""OpenCode Go near-miss selectors stay off native chat and send no HTTP.

Usage: python3 -B /abs/path/to/test_chat_wire_typo.py /abs/path/to/term-llm
"""

from pathlib import Path
import sys

from opencode_fixture import OC, answer


CONTROL = "glm-5.4-high"
CONTROL_MODEL = "glm-5.4"
CONTROL_EFFORT = "high"
CONTROL_PROMPT = "system model control"
CONTROL_REPLY = "a13 typo control reply"
DISCOVERY = "/_proxy/client/v2/providers"
CHAT_PATH = "/fixture/oc/chat/completions"

NEAR_MISSES = (
    ("case", "GLM-5.4"),
    ("case", "DeepSeek-V4.1-Flash"),
    ("case", "glm-5.4-High"),
    ("double suffix", "glm-5.4-high-max"),
    ("double suffix", "deepseek-v4.1-flash-high-max"),
    ("double suffix", "deepseek-v4.1-flash-fast-max-high"),
    ("whitespace within id", "glm -5.4"),
    ("whitespace within id", "glm-5.4 high"),
    ("whitespace within id", "deepseek-v4.1-flash high"),
    ("nonexistent variant", "glm-5.4-ultra"),
    ("nonexistent variant", "glm-5.9"),
    ("nonexistent variant", "glm-5.2-low"),
    ("nonexistent variant", "kimi-k3-low"),
)


def ask_args(selected):
    return (
        "ask",
        "--text",
        "--no-spinner",
        "-p",
        f"opencode-go:{selected}",
        CONTROL_PROMPT,
    )


def check_control(f):
    f.turns.append(answer(CONTROL_REPLY))
    result = f.run(*ask_args(CONTROL))
    assert result.returncode == 0, (
        CONTROL,
        result.returncode,
        result.stdout,
        result.stderr,
    )
    assert result.stdout.strip() == CONTROL_REPLY, (result.stdout, result.stderr)
    assert f.token not in result.stdout and f.token not in result.stderr, (
        "fixture token leaked"
    )
    trace = [(request["method"], request["path"]) for request in f.requests]
    assert trace == [("GET", DISCOVERY), ("POST", CHAT_PATH)], trace
    assert len(f.posts) == 1, f.posts
    post = f.posts[0]
    assert post["headers"].get("authorization") == f"Bearer {f.token}", (
        post["headers"]
    )
    body = post["body"]
    assert isinstance(body, dict), body
    assert body.get("model") == CONTROL_MODEL, body.get("model")
    assert body.get("reasoning_effort") == CONTROL_EFFORT, (
        body.get("reasoning_effort")
    )
    assert body.get("stream") is True, body


def check_near_miss(f, category, selected):
    before_requests = len(f.requests)
    before_posts = len(f.posts)
    result = f.run(*ask_args(selected))
    assert result.returncode != 0, (
        category,
        selected,
        "unexpected success",
        result.stdout,
    )
    assert len(f.requests) == before_requests, (
        category,
        selected,
        "selector sent HTTP",
        [(request["method"], request["path"]) for request in f.requests[before_requests:]],
    )
    assert len(f.posts) == before_posts, (
        category,
        selected,
        "selector sent inference POST",
    )
    assert f.token not in result.stdout and f.token not in result.stderr, (
        category,
        selected,
        "fixture token leaked",
    )


def main(binary):
    with OC(binary) as f:
        check_control(f)
        for category, selected in NEAR_MISSES:
            check_near_miss(f, category, selected)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]))
    print("OK: OpenCode Go near-miss selectors stay off native chat with no HTTP")
