#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_images_limits.py /path/to/built-blood-cli."""

import base64
from pathlib import Path
import sys

from ask_images_fixture import MODEL, PROMPT, SENTINEL, fixture, png


PNG_LIMIT = 512 * 1024
HARD_LIMIT = 4096
INLINE_LIMIT = 256
PNG_BUDGET_ERROR = b"ask PNG attachments exceed the byte limit"
PNG_URL_PREFIX = "data:image/png;base64,"


def run_case(binary, label, hard, *, file_png=None, pipe_png=None, error=None):
    with fixture(binary, stdin_max_bytes=hard, inline_stdin_max_bytes=INLINE_LIMIT) as case:
        args = []
        if file_png is not None:
            attachment = case.root / "screenshot.bin"
            attachment.write_bytes(file_png)
            args.extend(("-f", str(attachment)))
        result = case.ask(*args, stdin=pipe_png if pipe_png is not None else b"")
        if error is not None:
            assert result.returncode > 0, f"{label}: expected a controlled rejection"
            assert not case.attempts, f"{label}: contacted provider despite overflow"
            assert not result.stdout, f"{label}: unexpected stdout on rejection"
            assert error in result.stderr, f"{label}: missing byte-limit diagnostic"
            return

        assert result.returncode == 0, f"{label}: ask failed (exit {result.returncode})"
        assert result.stdout.strip() == SENTINEL.encode(), f"{label}: missing inference reply"
        assert len(case.requests) == 1, f"{label}: expected exactly one inference"
        path, body = case.requests[0]
        assert path == "/v1/chat/completions", f"{label}: unexpected inference route"
        assert case.attempts == [("POST", path)], f"{label}: extra provider attempt"
        assert body.get("model") == MODEL, f"{label}: unexpected model"
        users = [m["content"] for m in body["messages"] if m["role"] == "user"]
        assert len(users) == 1 and isinstance(users[0], list), f"{label}: no multimodal user turn"
        text, *images = users[0]
        assert text == {"type": "text", "text": PROMPT}, f"{label}: prompt changed"
        expected = [raw for raw in (file_png, pipe_png) if raw is not None]
        assert len(images) == len(expected), f"{label}: wrong image count"
        for index, (part, raw) in enumerate(zip(images, expected)):
            assert part.get("type") == "image_url", f"{label}: image {index} was not structured"
            url = part["image_url"]["url"]
            assert url.startswith(PNG_URL_PREFIX), f"{label}: image {index} was not a PNG data URL"
            decoded = base64.b64decode(url[len(PNG_URL_PREFIX):], validate=True)
            assert decoded == raw, f"{label}: image {index} bytes or order changed"


def exact_png(size):
    raw = png(size)
    assert len(raw) == size, f"invalid fixture size, expected {size} bytes"
    return raw


def check(binary):
    exact = exact_png(HARD_LIMIT)
    over = exact_png(HARD_LIMIT + 1)
    assert HARD_LIMIT + 1 < PNG_LIMIT
    run_case(binary, "pipe at hard limit", HARD_LIMIT, pipe_png=exact)
    run_case(binary, "pipe one over hard limit", HARD_LIMIT, pipe_png=over,
             error=f"stdin exceeds ask.stdin_max_bytes limit of {HARD_LIMIT} bytes".encode())
    run_case(binary, "file at hard limit", HARD_LIMIT, file_png=exact)
    run_case(binary, "file one over hard limit", HARD_LIMIT, file_png=over,
             error=PNG_BUDGET_ERROR)
    run_case(binary, "hard overflow input is valid PNG", HARD_LIMIT + 1, file_png=over)

    # The configured hard limit is deliberately higher than the shared PNG
    # budget; neither the pipe read cap nor the raw -f cap causes rejection.
    hard = PNG_LIMIT + 2
    file_png = exact_png(192 * 1024)
    pipe_size = PNG_LIMIT - len(file_png)
    pipe_exact = exact_png(pipe_size)
    pipe_over = exact_png(pipe_size + 1)
    run_case(binary, "shared limit: file alone", hard, file_png=file_png)
    run_case(binary, "shared limit: larger pipe alone", hard, pipe_png=pipe_over)
    run_case(binary, "file and pipe at shared limit", hard, file_png=file_png, pipe_png=pipe_exact)
    run_case(binary, "file and pipe one over shared limit", hard, file_png=file_png,
             pipe_png=pipe_over, error=PNG_BUDGET_ERROR)

    # Raw limits pass separately and together, but JSON escaping and base64
    # expansion exceed the existing transport limit. Never drop either part.
    with fixture(binary, stdin_max_bytes=hard) as case:
        text = case.root / "escaped.txt"
        text.write_bytes(b"<" * (96 * 1024))
        assert case.ask("-f", text).returncode == 0
        assert case.ask(stdin=exact_png(PNG_LIMIT)).returncode == 0
        assert len(case.attempts) == len(case.requests) == 2
        rejected = case.ask("-f", text, stdin=exact_png(PNG_LIMIT))
        assert rejected.returncode > 0 and not rejected.stdout
        assert b"request body too large" in rejected.stderr
        assert len(case.attempts) == 2, "oversized encoded request contacted the provider"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /path/to/built-blood-cli")
    check(Path(sys.argv[1]).resolve())
    print("OK: ask PNG per-source hard and shared file-plus-pipe byte limits are inclusive")
