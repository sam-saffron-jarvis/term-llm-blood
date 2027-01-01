#!/usr/bin/env python3
"""Check Ask PTY output modes: python3 -B tests/ask/test_stream_theme.py ./term-llm."""

import re

from ask_driver import Ask


MARKDOWN = """## Latency report

**Sydney** had the highest p95 at `247 ms`.

- Dublin: 191 ms
- Tokyo: 113 ms

```sh
wc -l latency.csv
```"""
SGR = rb"\x1b\[([0-9;:]*)m"
PALETTE = re.compile(rb"(?:^|[;:])(?:3[0-8]|4[0-8]|58|9[0-7]|10[0-7])(?:[;:]|$)")


def palette_styles(raw):
    return [style for style in re.findall(SGR, raw) if PALETTE.search(style)]


def check_rendered(text, raw, *, color):
    for line in (
        "Latency report",
        "Sydney had the highest p95 at 247 ms.",
        "• Dublin: 191 ms",
        "• Tokyo: 113 ms",
        "wc -l latency.csv",
    ):
        assert line in text, (line, text)
    for syntax in ("**Sydney**", "`247 ms`", "- Dublin:", "```"):
        assert syntax not in text, (syntax, text)

    if color:
        # Require color on the answer itself, not just on a status/spinner.
        styled_sydney = re.findall(rb"((?:\x1b\[[0-9;:]*m)+)Sydney", raw)
        assert any(palette_styles(prefix) for prefix in styled_sydney), raw
    else:
        # Cursor movement, resets and non-color SGR are still allowed.
        assert not palette_styles(raw), palette_styles(raw)


def check_text(raw):
    # Ignore PTY CRLF translation and the final line break(s) so this checks
    # literal Markdown, including all internal spacing, and no ANSI at all.
    assert raw.replace(b"\r\n", b"\n").rstrip(b"\n") == MARKDOWN.encode(), raw


def main():
    # Send complete Markdown in one SSE delta; intermediate syntax and timing
    # are not part of the theme contract.
    for env, color in (({}, True), ({"NO_COLOR": "1"}, False)):
        with Ask(tty=True, turns=[[MARKDOWN]], env=env) as s:
            assert s.finish() == 0, s.text
            check_rendered(s.text, s.stdout, color=color)

    with Ask(tty=True, args=["--text"], turns=[[MARKDOWN]]) as s:
        assert s.finish() == 0, s.text
        check_text(s.stdout)

    print("OK: Ask PTY renders color, honors NO_COLOR, and preserves Markdown with --text")


if __name__ == "__main__":
    main()
