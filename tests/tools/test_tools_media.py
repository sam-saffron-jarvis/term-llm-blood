#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_media.py ./term-llm.

Integrated regression for the Blood CLI view_image tool: a tiny synthetic PNG
is viewed through the local Ollama-compatible stub, and the follow-up request
must carry the base64 image attachment, not just textual metadata.
"""

import base64
import json
import re
import struct
import time
import zlib

from chat_driver import Chat


CALL_ID = "c1"
FILE_NAME = "pixel.png"
PROMPT = "Inspect pixel.png"
FINAL = "Final OK"
WIDTH, HEIGHT = 3, 2


def make_png(width=WIDTH, height=HEIGHT):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))

    colors = (
        (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255),
        (255, 255, 0, 255), (0, 255, 255, 255), (255, 0, 255, 255),
    )
    raw = b"".join(
        b"\x00" + b"".join(
            bytes(colors[(y * width + x) % len(colors)]) for x in range(width)
        )
        for y in range(height)
    )
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.text[-900:])


def check_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    assert "view_image" in tools, sorted(tools)
    schema = tools["view_image"].get("parameters") or {}
    assert schema.get("type") == "object", schema
    assert "file_path" in (schema.get("properties") or {}), schema
    assert "file_path" in (schema.get("required") or []), schema


def check():
    png = make_png()
    with Chat(args=("--tools", "view_image"), turns=[
        {"calls": [(CALL_ID, "view_image", {"file_path": FILE_NAME})]},
        [FINAL],
    ], start=.08, gap=.06, cols=80, rows=24) as s:
        image_path = s.root / FILE_NAME
        image_path.write_bytes(png)

        s.send(PROMPT + "\r")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 2)
        initial, followup = s.requests
        check_schema(initial)
        check_schema(followup)

        messages = followup["messages"]
        assert messages[:len(initial["messages"])] == initial["messages"], messages
        tail = messages[len(initial["messages"]):]
        assert len(tail) >= 2, tail
        assistant = tail[0]
        assert assistant.get("role") == "assistant", assistant
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 1, calls
        call = calls[0]
        assert call.get("id") == CALL_ID, call
        assert call["function"]["name"] == "view_image", call
        assert json.loads(call["function"]["arguments"]) == {
            "file_path": FILE_NAME
        }, call

        results = [m for m in tail if m.get("role") == "tool"]
        assert len(results) == 1, tail
        result = results[0]
        assert result.get("tool_call_id") == CALL_ID, result
        content = result.get("content")
        text = content if isinstance(content, str) else json.dumps(content)
        assert "image/png" in text, result
        assert "3x2" in text, result

        # The follow-up must carry the actual PNG bytes as a base64 data URL,
        # not just the textual metadata in the tool result message.
        matches = re.findall(
            r"data:image/png;base64,([A-Za-z0-9+/=]+)",
            json.dumps(messages, ensure_ascii=False),
        )
        assert len(matches) == 1, (len(matches), tail)
        raw = base64.b64decode(matches[0], validate=True)
        assert raw.startswith(b"\x89PNG\r\n\x1a\n"), raw[:16]
        assert len(raw) > 33, len(raw)
        width, height = struct.unpack(">II", raw[16:24])
        assert (width, height) == (WIDTH, HEIGHT), (width, height)
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat view_image sends PNG base64 attachment in followup")
