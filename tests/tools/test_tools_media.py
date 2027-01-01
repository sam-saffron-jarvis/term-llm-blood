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

from ask_driver import Ask, tool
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
        assert text == (f"Image loaded: {FILE_NAME}\nFormat: image/png\n"
                        f"Size: {len(png)} bytes\nDetail: auto"), result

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


def check_batches(ask):
    from tempfile import TemporaryDirectory
    from pathlib import Path

    first, second = make_png(), make_png(2, 3)
    with TemporaryDirectory(prefix="outside-media-") as outside:
        secret = Path(outside) / "secret.png"
        secret.write_bytes(make_png(6, 4))
        batch = [
            ("img1", "view_image", {"file_path": "one.png", "detail": "high"}),
            ("denied", "view_image", {"file_path": str(secret)}),
            ("img2", "view_image", {"file_path": "two.png"}),
            ("notes1", "read_file", {"path": "notes.txt"}),
        ]
        next_batch = [("notes2", "read_file", {"path": "notes.txt"})]
        args = ("--tools", "view_image,read_file")
        files = {"one.png": first, "two.png": second, "notes.txt": b"notes\n"}

        def put_files(run):
            for name, content in files.items():
                (run.root / name).write_bytes(content)
        if ask:
            turns = [[tool(id, name, json.dumps(fields), i) for i, (id, name, fields) in enumerate(calls)]
                     for calls in (batch, next_batch)] + [[FINAL]]
            with Ask(args=args, turns=turns, question=PROMPT, start=.08, gap=.01) as run:
                put_files(run)
                assert run.finish() == 0, (run.stdout, run.stderr)
                requests = run.requests
        else:
            turns = [{"calls": calls} for calls in (batch, next_batch)] + [[FINAL]]
            with Chat(args=args, turns=turns, start=.02, gap=.01) as run:
                put_files(run)
                run.send(PROMPT + "\r")
                run.expect(FINAL, timeout=8)
                requests = run.requests
                assert run.quit() == 0, run.text[-900:]
        assert len(requests) == 3, requests
        prefix = len(requests[0]["messages"])
        middle = requests[1]["messages"][prefix:]
        assert [msg["role"] for msg in middle] == ["assistant", "tool", "tool", "tool", "tool", "user"], middle
        assert [msg["tool_call_id"] for msg in middle[1:5]] == [call[0] for call in batch], middle
        assert not middle[2]["content"].startswith("Image loaded:"), middle[2]
        parts = middle[-1]["content"]
        assert [part["type"] for part in parts] == ["image_url", "image_url"], parts
        images = [part["image_url"] for part in parts]
        assert [image["detail"] for image in images] == ["high", "auto"], images
        assert [base64.b64decode(image["url"].split(",", 1)[1], validate=True)
                for image in images] == [first, second], images
        ending = requests[2]["messages"][prefix:]
        assert ending[:-2] == middle, ending
        assert [msg["role"] for msg in ending[-2:]] == ["assistant", "tool"], ending
        assert ending[-1]["tool_call_id"] == "notes2", ending


if __name__ == "__main__":
    check()
    check_batches(ask=True)
    check_batches(ask=False)
    print("OK: chat view_image sends PNG base64 attachment in followup")
