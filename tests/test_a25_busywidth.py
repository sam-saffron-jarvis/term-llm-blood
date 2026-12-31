#!/usr/bin/env python3
"""Exercise the developer footer across a real PTY resize mid-stream."""

import re

from footer25_fixture import Footer


IDENTITY = "developer · qwen3.5:9b"
FULL = IDENTITY + " · tools:7"
TOOLS = "read_file,write_file,edit_file,glob,grep,shell,ask_user"


def busy_seconds(view, cols, left, phase="Thinking"):
    status = view.status
    if len(status) != cols:
        return None
    match = re.fullmatch(
        re.escape(left) + rf" +[\u2801-\u28ff]  {phase} ([0-9]+)s", status
    )
    return int(match[1]) if match else None


def main():
    with Footer(cols=88, args=("@developer", "--tools", TOOLS)) as f:
        f.wait(lambda v: v.status == FULL)
        f.send("How many pears are ripe?\r")
        wide = f.wait(lambda v: busy_seconds(v, 88, FULL) is not None)
        started = busy_seconds(wide, 88, FULL)

        # The complete spinner and elapsed time win over the optional tools segment.
        f.resize(42)
        narrow = f.wait(lambda v: busy_seconds(v, 42, IDENTITY) is not None)
        narrowed = busy_seconds(narrow, 42, IDENTITY)
        assert narrowed >= started, narrow.status
        tick = f.wait(lambda v: (busy_seconds(v, 42, IDENTITY) or 0) > narrowed)

        f.resize(88)
        restored = f.wait(lambda v: busy_seconds(v, 88, FULL) is not None)
        assert busy_seconds(restored, 88, FULL) >= busy_seconds(tick, 42, IDENTITY)

        f.release()
        responding = f.wait(
            lambda v: busy_seconds(v, 88, FULL, "Responding") is not None
        )
        assert busy_seconds(responding, 88, FULL, "Responding") >= busy_seconds(
            restored, 88, FULL
        )
        f.finish()
        f.wait(lambda v: v.status == FULL)
        assert len(f.requests) == 1, f.requests


if __name__ == "__main__":
    main()
