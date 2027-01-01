#!/usr/bin/env python3
"""Ask a direct OpenCode Go glm-5.3 with the explicit CLI options available.

Run: python3 -B tests/opencode/test_chat_wire_options.py /absolute/path/to/term-llm

The ask command exposes --max-output-tokens, --tools and -m. It has no
temperature or top_p flag or config key, so those fields must stay absent.
A request with tools uses automatic tool choice.
All requests stay on the synthetic loopback /v1/chat/completions fixture.
"""

import sys
from pathlib import Path

from opencode_fixture import OC, answer


MODEL = "glm-5.3"
PROMPT = "Options fixture prompt."
SYSTEM = "Options system marker."
REPLY_LIMIT = "Options limited reply"
REPLY_CAPPED = "Options capped reply"
REPLY_PLAIN = "Options plain reply"
DIRECT_KEY = "fixture-options-key-0123456789"
GLM_53_LIMIT = 131072
CHAT_PATH = "/v1/chat/completions"


def write_direct_config(f):
    f.config.write_text(
        "default_provider: opencode-go\n"
        "providers:\n"
        "  opencode-go:\n"
        "    type: opencode-go\n"
        f"    model: {MODEL}\n"
        f'    base_url: "{f.url}/v1"\n'
        f'    api_key: "{DIRECT_KEY}"\n',
        encoding="utf-8",
    )


def run_ask(f, selection, *options):
    return f.run(
        "ask", "--text", "--no-spinner",
        "-p", f"opencode-go:{selection}",
        *options, PROMPT,
    )


def check_result(result, reply):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stdout.strip() == reply, (result.stdout, result.stderr)


def check_wire(post, *, model, effort, max_tokens):
    assert post["path"] == CHAT_PATH, post["path"]
    body = post["body"]
    assert isinstance(body, dict), post
    assert body.get("model") == model, body
    assert body.get("stream") is True, body
    if effort is None:
        assert "reasoning_effort" not in body, body
    else:
        assert body.get("reasoning_effort") == effort, body
    if max_tokens is None:
        assert "max_tokens" not in body, body
    else:
        assert body.get("max_tokens") == max_tokens, body
    # These ask options are unavailable from the CLI and config.
    for key in ("temperature", "top_p"):
        assert key not in body, (key, body)
    return body


def check(binary):
    with OC(binary) as f:
        write_direct_config(f)
        f.turns = [answer(REPLY_LIMIT), answer(REPLY_CAPPED), answer(REPLY_PLAIN)]

        # Explicit max output tokens, system message and read_file selection.
        result = run_ask(
            f, MODEL, "-m", SYSTEM,
            "--max-output-tokens", "2048", "--tools", "read_file",
        )
        check_result(result, REPLY_LIMIT)
        post, = f.posts
        body = check_wire(post, model=MODEL, effort=None, max_tokens=2048)
        tools = body.get("tools")
        assert body.get("tool_choice") == "auto", body
        assert [(t["type"], t["function"]["name"]) for t in tools] == [
            ("function", "manage_workspace"), ("function", "read_file"),
        ], tools
        tool = tools[1]
        assert tool.get("type") == "function", tool
        function = tool.get("function")
        assert function.get("name") == "read_file", function
        assert isinstance(function.get("parameters"), dict), function
        messages = body.get("messages")
        assert [message.get("role") for message in messages] == ["system", "user"], messages
        assert messages[0].get("content") == SYSTEM, messages
        assert messages[1].get("content") == PROMPT, messages

        # A suffix selects the effort; max_tokens is capped at glm-5.3's limit.
        before = len(f.posts)
        result = run_ask(
            f, f"{MODEL}-high", "--max-output-tokens", "200000",
        )
        check_result(result, REPLY_CAPPED)
        post, = f.posts[before:]
        body = check_wire(post, model=MODEL, effort="high", max_tokens=GLM_53_LIMIT)
        assert "tools" not in body, body

        # Defaults omit every unset option rather than inventing values.
        before = len(f.posts)
        result = run_ask(f, MODEL)
        check_result(result, REPLY_PLAIN)
        post, = f.posts[before:]
        body = check_wire(post, model=MODEL, effort=None, max_tokens=None)
        for key in ("tools", "max_tokens", "temperature", "top_p", "tool_choice"):
            assert key not in body, (key, body)

        assert len(f.posts) == 3, f.requests
        assert [p["path"] for p in f.posts] == [CHAT_PATH] * 3, f.posts
        assert all(r["method"] == "POST" for r in f.requests), f.requests


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: direct glm-5.3 ask serializes supported options and omits unavailable ones")


if __name__ == "__main__":
    main()
