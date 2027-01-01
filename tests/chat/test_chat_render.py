#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_chat_render.py ./term-llm."""

import re
from time import monotonic

from chat_driver import Chat


PREVIEW = "Resize keeps the partial answer intact."
TAIL = "The final delta arrived."
WRAPPED = re.compile(r"\s+".join(map(re.escape, PREVIEW.split())))
ELAPSED = re.compile(r"\bThinking\s+[1-9][0-9]*s\b")
ALT_MODE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")
SGR = re.compile(rb"\x1b\[([0-9;:]*)m")
COLOR = re.compile(rb"(?:^|[;:])(?:3[0-8]|4[0-8]|58|9[0-7]|10[0-7])(?:[;:]|$)")


def wait_for(s, predicate, *, timeout=5, since=0):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = predicate(s.text[since:])
        if result:
            return result
        s.read(0.025)
    raise AssertionError(s.text[since:][-1200:])


def settle(s, seconds):
    # Keep reading the PTY while the fixture sends its terminal SSE event.
    deadline = monotonic() + seconds
    while (remaining := deadline - monotonic()) > 0:
        s.read(min(0.05, remaining))


def wrapped_preview(text):
    return any("\n" in match[0] for match in WRAPPED.finditer(text))


def quit_without_replay(s, *markers):
    assert s.quit() == 0, s.text[-1200:]
    assert len(s.requests) == 1, ("redraw or exit replayed the request", s.requests)
    assert s.requests[0].get("stream") is True, s.requests

    modes = [m for m in ALT_MODE.finditer(s.raw)
             if {b"47", b"1047", b"1049"}.intersection(m[1].split(b";"))]
    assert modes and modes[0][2] == b"h" and modes[-1][2] == b"l", modes
    restored = SGR.sub(b"", s.raw[modes[-1].end():])
    for marker in markers:
        assert marker.encode() not in restored, ("transcript replayed after screen restore", restored)


def streaming_resize():
    prompt = "Report the stream status"
    gap = 2.5
    with Chat(turns=[[PREVIEW, f"\n\n{TAIL}"]], start=2.0, gap=gap) as s:
        s.send(prompt + "\r")
        # Check a positive elapsed value during the pre-response wait, without
        # depending on the animation glyph or the number of rendered frames.
        spinner = wait_for(s, ELAPSED.search)
        assert PREVIEW not in s.text[:spinner.end()], s.text[-1200:]
        s.expect(PREVIEW)
        assert TAIL not in s.text, "chat buffered the first delta"

        narrow_start = len(s.text)
        s.resize(25, 16)
        wait_for(s, wrapped_preview, since=narrow_start)
        assert TAIL not in s.text, "narrow redraw waited for the next delta"

        wide_start = len(s.text)
        s.resize(80, 24)
        wait_for(s, lambda text: PREVIEW in text, since=wide_start)
        assert TAIL not in s.text, "wide redraw waited for the next delta"

        s.expect(TAIL)
        settle(s, gap + 0.1)
        quit_without_replay(s, prompt, PREVIEW, TAIL)


def plain_sanitized_render():
    prompt = "Check the terminal output"
    prefix = "Café before"
    csi = "\x1b[?9876"
    osc_payload = "52;c;chat-control-probe"
    parts = [f"{prefix} {csi}", f"h\x1b]{osc_payload}", "\x07after. La\x00\x08\x7ften\rcy is **low**."]
    answer = f"{prefix} after. Latency is low."
    gap = 0.35
    with Chat(turns=[parts], gap=gap, env={"NO_COLOR": "1", "COLORTERM": "truecolor"}) as s:
        s.send(prompt + "\r")
        s.expect(prefix)
        # The incremental cursor may already be within a completed frame;
        # search the full render history for the joined, styled answer.
        wait_for(s, lambda text: answer in text)
        settle(s, gap + 0.1)
        quit_without_replay(s, prompt, prefix)

        # Check bytes, not text: the driver's text view strips ANSI escapes.
        for probe in (csi.encode(), osc_payload.encode(), b"\x07", b"\x00", b"\x08", b"\x7f", b"ten\rcy"):
            assert probe not in s.raw, ("provider controls reached the terminal", probe)
        assert b"**low**" not in s.raw, "Markdown emphasis leaked into plain rendering"
        colors = [params for params in SGR.findall(s.raw) if COLOR.search(params)]
        assert not colors, ("NO_COLOR produced color SGR", colors)


if __name__ == "__main__":
    streaming_resize()
    plain_sanitized_render()
    print("OK: chat renders streaming updates, reflows, sanitizes, and exits without replay")
