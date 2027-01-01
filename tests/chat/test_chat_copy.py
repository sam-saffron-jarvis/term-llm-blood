#!/usr/bin/env python3
"""Copy source Markdown by ordinal and rendered text by mouse range."""

import base64
import re

from chat_driver import Chat


OSC52 = re.compile(rb"\x1b\]52;c;([A-Za-z0-9+/=]+)(?:\x1b\\|\x07)")
POSITION = re.compile(rb"\x1b\[(\d+);1H\x1b\[2K")
SGR = re.compile(rb"\x1b\[[0-9;:]*m")


def clipboard(raw):
    return [base64.b64decode(match) for match in OSC52.findall(raw)]


first = "**FIRST** source markup"
second = "DRAG_TEXT e\u0301界 WORLD"
# Prefer OSC 52 (as Go does over interactive SSH), never touch the host clipboard.
with Chat(cols=90, rows=26, env={"SSH_CONNECTION": "test loopback"},
          turns=[[first], [second], ["STILL-ALIVE"]], gap=.01) as s:
    s.send("/copy\r")
    s.expect("Nothing to copy yet")
    assert not clipboard(s.raw)
    s.send("one\r")
    s.expect("FIRST")
    s.expect_idle()
    s.send("two\r")
    s.expect("DRAG_TEXT")
    s.expect_idle()

    s.send("/copy 2\r")
    s.expect("Copied response 2")
    assert clipboard(s.raw)[-1] == first.encode(), clipboard(s.raw)
    s.send("/copy 0\r")
    s.expect("Usage: /copy [N]")
    s.send("/copy 3\r")
    s.expect("Only 2 assistant responses are loaded")
    assert clipboard(s.raw) == [first.encode()], clipboard(s.raw)
    s.send("\x19")
    s.expect("Copied latest response")
    assert clipboard(s.raw)[-1] == second.encode(), clipboard(s.raw)

    # Discover the on-screen text row from the renderer's writes. Its first
    # character is visible at column 1; copying the drag must not copy Markdown.
    marker = s.raw.rfind(b"DRAG_TEXT")
    match = list(POSITION.finditer(s.raw, 0, marker))[-1]
    assert SGR.sub(b"", s.raw[match.end():marker]) == b"", s.raw[match.end():marker]
    row = int(match.group(1))
    s.send(f"\x1b[<0;1;{row}M\x1b[<32;10;{row}M\x1b[<0;10;{row}m")
    s.read(.15)
    assert b"\x1b[7mDRAG_TEXT\x1b[m" in s.raw, s.raw[-1200:]
    s.send("\x03")
    s.expect("Copied selection")
    assert clipboard(s.raw)[-1] == b"DRAG_TEXT", clipboard(s.raw)

    s.send("three\r")
    s.expect("STILL-ALIVE")
    assert len(s.requests) == 3, s.requests
    assert s.quit() == 0, s.text

with Chat(cols=90, rows=26, env={"SSH_CONNECTION": "test loopback"},
          turns=[["**COMPLETED**"], ["LIVE-PARTIAL", " plus final"]], gap=1.2) as s:
    s.send("previous\r")
    s.expect("COMPLETED")
    s.expect_idle()
    s.send("stream now\r")
    s.expect("LIVE-PARTIAL")
    s.send("/copy 1\r")
    s.expect("Copied response 1")
    assert clipboard(s.raw)[-1] == b"**COMPLETED**", clipboard(s.raw)
    s.send("/copy\r")
    s.expect("Copied latest response")
    assert clipboard(s.raw)[-1] == b"LIVE-PARTIAL", clipboard(s.raw)
    s.expect("plus final")
    s.expect_idle()
    assert len(s.requests) == 2, s.requests
    assert s.quit() == 0, s.text

print("OK: /copy [N] and Ctrl+Y copy source; Ctrl+C copies a mouse selection without stopping chat")
