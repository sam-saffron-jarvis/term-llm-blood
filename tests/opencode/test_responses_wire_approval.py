#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_approval.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import subprocess
import sys

from opencode_fixture import OC, rcall, resp


MODEL = "gpt-6-luna"
TOOL = "write_file"
CALL_ID = "denied-write"
TARGET = "guarded-note.txt"
ORIGINAL = b"Keep this synthetic note unchanged.\n"
FINAL = "The tool could not write the note."


def check(binary):
    arguments = {"path": TARGET, "content": "This replacement must not be written.\n"}
    with OC(binary) as f:
        target = f.root / TARGET
        target.write_bytes(ORIGINAL)
        before = target.stat()
        f.turns = [rcall(TOOL, arguments, ident=CALL_ID), resp(FINAL)]

        # input creates an empty stdin pipe, not an interactive approval terminal.
        result = subprocess.run(
            [str(f.binary), "ask", "--approval", "prompt", "--porcelain", "--no-spinner", "--no-session",
             "--tools", TOOL, "-p", f"opencode-go:{MODEL}-low",
             f"Replace the contents of {TARGET}."],
            cwd=f.root, env=f.env, input="", text=True, capture_output=True, timeout=20,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout.strip() == FINAL, result.stdout
        assert target.read_bytes() == ORIGINAL, "denied write changed the file"
        after = target.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns), (
            before, after,
        )

        assert [post["path"] for post in f.posts] == ["/fixture/oc/responses"] * 2, f.requests
        initial, followup = (post["body"] for post in f.posts)
        assert initial["model"] == followup["model"] == MODEL, f.posts
        assert any(tool["type"] == "function" and tool["name"] == TOOL
                   for tool in initial["tools"]), initial["tools"]
        items = followup["input"]
        assert items[:-2] == initial["input"], items
        call, receipt = items[-2:]
        assert call["type"] == "function_call" and call["call_id"] == CALL_ID, call
        assert call["name"] == TOOL and json.loads(call["arguments"]) == arguments, call
        assert receipt["type"] == "function_call_output" and receipt["call_id"] == CALL_ID, receipt
        rejection = receipt["output"].lower()
        assert "denied" in rejection and "interactive approval required" in rejection, receipt


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check(sys.argv[1])
    print("OK: Luna receives the piped write_file approval denial without a write")
