#!/usr/bin/env python3
"""Do not display or attach rejected files, including control-bearing text."""

import json

from ask_driver import Ask, tool


REJECTED = {
    "without-extension": b"plain text followed by a C1 control: \xc2\x85",
    "bad.md": b"title\x00not text",
    "bad.html": b"",
    "bad.txt": b"RIFFnot a WAV",
    "bad.dat": b"abcdftypno valid MP4 box",
}


if __name__ == "__main__":
    names = [" \t\n"] + list(REJECTED)
    calls = [tool(f"c{i}", "show_media", json.dumps({"path": name}), i) for i, name in enumerate(names)]
    with Ask(args=("--yolo", "--tools", "show_media"), turns=[calls, ["Done."]],
             start=.08, gap=.01) as run:
        for name, data in REJECTED.items():
            (run.root / name).write_bytes(data)
        assert run.finish() == 0, (run.stdout, run.stderr)
        assert len(run.requests) == 2, run.requests
        tail = run.requests[1]["messages"][len(run.requests[0]["messages"]):]
        assert [msg["role"] for msg in tail] == ["assistant"] + ["tool"] * len(names), tail
        assert tail[1]["content"] == "Error [INVALID_PARAMS]: path is required", tail[1]
        for msg in tail[2:]:
            assert msg["content"].startswith("Error [UNSUPPORTED_FORMAT]: unsupported media format"), msg
        assert b"[Media preview]" not in run.stderr
