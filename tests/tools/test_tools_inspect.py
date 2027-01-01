#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_inspect.py ./term-llm.

Integrated regression for the opt-in inspect_media local tool: a model-issued
metadata call on a small synthetic stdlib-wave fixture in the chat cwd returns
bounded WAV metadata to the follow-up request. No approval, live media, or
network input is involved.
"""

import json
import time
import wave

from chat_driver import Chat

CALL_ID = "c1"
PROMPT = "inspect the wave metadata"
FINAL = "Final OK"
NAME = "inspect_media"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.025)
    assert len(s.requests) == count, (count, len(s.requests), s.text[-900:])
    return s.requests[count - 1]


def tool_map(request):
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }


def check_schema(request):
    functions = tool_map(request)
    assert set(functions) == {NAME, "manage_workspace"}, functions
    schema = functions[NAME]["parameters"]
    assert schema.get("type") == "object", schema
    assert schema.get("required") == ["path"], schema
    assert schema.get("additionalProperties") is False, schema
    props = schema.get("properties") or {}
    assert set(props) == {
        "path", "mode", "start_ms", "end_ms", "fps",
        "max_width", "max_height", "include_audio",
    }, props
    assert props["path"].get("type") == "string", props["path"]
    assert props["mode"].get("type") == "string", props["mode"]
    assert props["mode"].get("enum") == ["metadata", "read"], props["mode"]
    assert props["mode"].get("default") == "metadata", props["mode"]
    assert props["start_ms"].get("type") == "integer", props["start_ms"]
    assert props["start_ms"].get("minimum") == 0, props["start_ms"]
    assert props["end_ms"].get("type") == "integer", props["end_ms"]
    assert props["end_ms"].get("minimum") == 1, props["end_ms"]
    assert props["fps"].get("type") == "integer", props["fps"]
    assert props["fps"].get("minimum") == 0, props["fps"]
    assert props["fps"].get("maximum") == 12, props["fps"]
    assert props["fps"].get("default") == 1, props["fps"]
    for key in ("max_width", "max_height"):
        prop = props[key]
        assert prop.get("type") == "integer", (key, prop)
        assert prop.get("minimum") == 1, (key, prop)
        assert prop.get("maximum") == 640, (key, prop)
        assert prop.get("default") == 480, (key, prop)
    assert props["include_audio"].get("type") == "boolean", props["include_audio"]
    assert props["include_audio"].get("default") is False, props["include_audio"]


def check():
    turns = [
        {"calls": [(CALL_ID, NAME, {"path": "tone.wav"})]},
        [FINAL],
    ]
    with Chat(args=("--no-search", "--tools", NAME), turns=turns, start=.08, gap=.06) as s:
        # A 0.5 s, 8 kHz mono 16-bit PCM WAV: 44-byte header plus 8000 samples.
        tone = s.root / "tone.wav"
        with wave.open(str(tone), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 4000)
        size = tone.stat().st_size
        assert size == 8044, size

        s.send(PROMPT + "\r")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 2)
        initial, followup = s.requests
        check_schema(initial)
        check_schema(followup)

        messages = followup["messages"]
        assert messages[:-2] == initial["messages"], messages
        assistant, result = messages[-2:]
        assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 1, calls
        call = calls[0]
        assert call.get("id") == CALL_ID, call
        assert call.get("type") == "function", call
        assert call["function"].get("name") == NAME, call
        assert json.loads(call["function"]["arguments"]) == {"path": "tone.wav"}, call
        assert result.get("tool_call_id") == CALL_ID, result

        expected = (
            f'Sampled inspection of "tone.wav" (audio/wav, {size} bytes).\n'
            "Duration: 500 ms\n"
            "Video: none\n"
            "Audio: pcm_s16le, 8000 Hz, 1 channel(s)"
        )
        content = result.get("content")
        assert content == expected, (content, expected)
        # Metadata only: bounded text, never the audio payload.
        assert len(content) < 512 and "RIFF" not in content, content
        assert [m for m in messages if m.get("role") == "user"] == [
            {"role": "user", "content": PROMPT}
        ], messages
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: inspect_media returns bounded synthetic WAV metadata to the follow-up")
