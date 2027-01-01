#!/usr/bin/env python3
"""Go inspect_media rejects nonlocal paths and bad intervals before decoding."""

import json

from ask_driver import Ask, tool


CASES = [
    ({"path": "https://example.invalid/clip.mp4"}, "path must name a local file, not a URL or network share"),
    ({"path": "file:/local.wav"}, "path must name a local file, not a URL or network share"),
    ({"path": "demo.wav", "mode": "read"}, "mode=read requires start_ms and end_ms"),
    ({"path": "demo.wav", "include_audio": True}, "sampling arguments require mode=read"),
    ({"path": "demo.wav", "mode": "read", "start_ms": 90, "end_ms": 90},
     "invalid sample range: require 0 <= start_ms < end_ms <= 86400000, with an interval up to 12000 ms"),
    ({"path": "demo.wav", "mode": "read", "start_ms": 0, "end_ms": 1500, "fps": 12},
     "invalid sample range: fps must be 0–12 and the interval must request at most 12 frames"),
    ({"path": "demo.wav", "mode": "read", "start_ms": 0, "end_ms": 100, "fps": 0},
     "invalid sample range: request frames, audio, or both"),
]


if __name__ == "__main__":
    calls = [tool(f"c{i}", "inspect_media", json.dumps(args), i) for i, (args, _) in enumerate(CASES)]
    with Ask(args=("--yolo", "--tools", "inspect_media"), turns=[calls, ["Done."]], start=.02, gap=.01) as run:
        assert run.finish() == 0, (run.stdout, run.stderr)
        assert len(run.requests) == 2, run.requests
        tail = run.requests[1]["messages"][len(run.requests[0]["messages"]):]
        assert [msg["role"] for msg in tail] == ["assistant"] + ["tool"] * len(CASES), tail
        assert [msg["tool_call_id"] for msg in tail[1:]] == [f"c{i}" for i in range(len(CASES))]
        assert [msg["content"] for msg in tail[1:]] == [f"Error [INVALID_PARAMS]: {msg}" for _, msg in CASES]
