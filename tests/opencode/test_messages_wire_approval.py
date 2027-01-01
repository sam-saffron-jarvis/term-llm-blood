#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_approval.py /absolute/path/to/term-llm."""

from pathlib import Path
import subprocess
import sys

from opencode_fixture import OC, mcall, msg


def check(binary):
    model, tool, ident = "minimax-m3", "write_file", "toolu_denied_write"
    arguments = {"path": "guarded-note.txt", "content": "This must not be written.\n"}
    original = b"Keep this synthetic note unchanged.\n"
    final = "The tool could not write the note."
    with OC(binary) as f:
        target = f.root / arguments["path"]
        target.write_bytes(original)
        before = target.stat()
        f.turns = [mcall(tool, arguments, ident), msg(final)]

        # Empty piped stdin cannot approve a write interactively.
        result = subprocess.run(
            [str(f.binary), "ask", "--approval", "prompt", "--porcelain", "--no-spinner", "--no-session",
             "--tools", tool, "-p", f"opencode-go:{model}", "Replace the guarded note."],
            cwd=f.root, env=f.env, input="", text=True, capture_output=True, timeout=20,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert target.read_bytes() == original, "denied write changed the file"
        after = target.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

        assert [p["path"] for p in f.posts] == ["/fixture/oc/messages/v1/messages"] * 2, f.requests
        initial, followup = (p["body"] for p in f.posts)
        assert initial["model"] == followup["model"] == model, f.posts
        assert any(t["name"] == tool for t in initial["tools"]), initial["tools"]
        messages = followup["messages"]
        assert messages[:-2] == initial["messages"], messages
        assistant, user = messages[-2:]
        assert assistant["role"] == "assistant" and user["role"] == "user", messages
        call, = assistant["content"]
        assert call == {"type": "tool_use", "id": ident, "name": tool, "input": arguments}, call
        receipt, = user["content"]
        assert receipt["type"] == "tool_result" and receipt["tool_use_id"] == ident, receipt
        rejection = receipt["content"].lower()
        assert "denied" in rejection and "interactive approval required" in rejection, receipt


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check(sys.argv[1])
    print("OK: minimax-m3 receives the piped write_file approval denial without a write")
