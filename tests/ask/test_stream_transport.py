#!/usr/bin/env python3
"""Check ask SSE framing and UTF-8: python3 -B tests/ask/test_stream_transport.py ./term-llm."""

import json

from ask_driver import Ask, delta


FIRST = "Latency check 🧪: שלום"
LAST = "\n**Sydney:** 247 ms."
EXPECTED = (FIRST + LAST + "\n\n").encode("utf-8")


def first_event():
    choices = json.dumps(delta(FIRST)["choices"], ensure_ascii=False)
    # The two data fields form one JSON object, with a comment between them.
    return (
        ": keepalive\r\n\r\n"
        "data: {\"choices\":\r\n"
        ": still streaming\r\n"
        f"data: {choices}}}\r\n\r\n"
    ).encode("utf-8")


def pieces(fragmented):
    frame = first_event()
    if not fragmented:
        return [frame, LAST]

    # The fixture pauses at piece boundaries, not merely between writes. Put
    # those pauses inside the SSE field name, inside both UTF-8 code points,
    # and between CR and LF at the frame boundary, even without HTTP chunks.
    cuts = [
        frame.index(b'data:') + 2,
        frame.index("🧪".encode("utf-8")) + 2,
        frame.index("ש".encode("utf-8")) + 1,
        len(frame) - 3,
        len(frame) - 1,
    ]
    return [frame[a:b] for a, b in zip([0, *cuts], [*cuts, len(frame)])] + [LAST]


def check(framing, split):
    with Ask(turns=[pieces(bool(split))], gap=.05, framing=framing, split=split) as s:
        code = s.finish()
        assert code == 0, (code, s.stdout, s.stderr)
        assert s.stdout == EXPECTED, (s.stdout, EXPECTED)
        assert s.stderr == b"", s.stderr
        assert len(s.requests) == 1, s.requests
        assert s.requests[0].get("stream") is True, s.requests[0]


if __name__ == "__main__":
    for framing in ("length", "chunked", "close"):
        for split in (0, 1):
            try:
                check(framing, split)
            except AssertionError as exc:
                raise AssertionError(f"{framing}, split={split}: {exc}") from exc

    print("OK: ask SSE framing and split UTF-8 over length, chunked, and close")
