#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_approval.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import subprocess
import sys

from opencode_fixture import OC, answer, call


MODEL = "glm-5.3-fast"
TOOL = "write_file"
CALL_ID = "denied-write"
TARGET = "guarded-note.txt"
ORIGINAL = b"Keep this synthetic note unchanged.\n"
REPLACEMENT = "Synthetic replacement that must not be written.\n"
FINAL = "The tool could not write the note."


def check(binary):
    arguments = {"path": TARGET, "content": REPLACEMENT}
    with OC(binary) as f:
        target = f.root / TARGET
        target.write_bytes(ORIGINAL)
        before = target.stat()
        f.turns = [call(TOOL, arguments, ident=CALL_ID), answer(FINAL)]

        # An empty stdin pipe cannot approve a write; stdout/stderr are also pipes.
        result = subprocess.run(
            [str(f.binary), "ask", "--approval", "prompt", "--porcelain", "--no-spinner", "--no-session",
             "--tools", TOOL, "-p", f"opencode-go:{MODEL}",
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

        assert [post["path"] for post in f.posts] == ["/fixture/oc/chat/completions"] * 2, f.requests
        initial, followup = (post["body"] for post in f.posts)
        assert initial["model"] == followup["model"] == MODEL, f.posts
        assert TOOL in [tool["function"]["name"] for tool in initial["tools"]
                        if tool["type"] == "function"], initial["tools"]
        messages = followup["messages"]
        assert messages[:-2] == initial["messages"], messages
        assistant, receipt = messages[-2:]
        assert assistant["role"] == "assistant", assistant
        tool_call, = assistant["tool_calls"]
        assert tool_call["id"] == CALL_ID, tool_call
        assert tool_call["function"]["name"] == TOOL, tool_call
        assert json.loads(tool_call["function"]["arguments"]) == arguments, tool_call
        assert receipt["role"] == "tool" and receipt["tool_call_id"] == CALL_ID, receipt
        rejection = receipt["content"].lower()
        assert "denied" in rejection and "interactive approval required" in rejection, receipt


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check(sys.argv[1])
    print("OK: glm-5.3-fast receives the piped write_file approval denial without a write")
