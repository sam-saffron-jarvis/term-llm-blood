#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_approval.py /absolute/path/to/term-llm."""

from pathlib import Path
import subprocess
import sys

from opencode_fixture import OC, gcall, gem


def check(binary):
    model, tool, ident = "gemini-4-argon", "write_file", "call_denied_write"
    arguments = {"path": "guarded-note.txt", "content": "This must not be written.\n"}
    original = b"Keep this synthetic note unchanged.\n"
    final = "The tool could not write the note."
    with OC(binary) as f:
        target = f.root / arguments["path"]
        target.write_bytes(original)
        before = target.stat()
        f.turns = [gcall(tool, arguments, ident), gem(final)]

        # Empty piped stdin cannot approve a write interactively.
        result = subprocess.run(
            [str(f.binary), "ask", "--approval", "prompt", "--porcelain", "--no-spinner", "--no-session",
             "--tools", tool, "-p", f"opencode-go:{model}-low", "Replace the guarded note."],
            cwd=f.root, env=f.env, input="", text=True, capture_output=True, timeout=20,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert target.read_bytes() == original, "denied write changed the file"
        after = target.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

        route = f"/fixture/oc/gemini/models/{model}:streamGenerateContent?alt=sse"
        assert [p["path"] for p in f.posts] == [route] * 2, f.requests
        initial, followup = (p["body"] for p in f.posts)
        assert any(d["name"] == tool for t in initial["tools"]
                   for d in t["functionDeclarations"]), initial["tools"]
        contents = followup["contents"]
        assert contents[:-2] == initial["contents"], contents
        assistant, user = contents[-2:]
        assert assistant["role"] == "model" and user["role"] == "user", contents
        call, = assistant["parts"]
        assert call == {"functionCall": {"id": ident, "name": tool, "args": arguments}}, call
        receipt, = user["parts"]
        response = receipt["functionResponse"]
        assert response["id"] == ident and response["name"] == tool, receipt
        rejection = response["response"]["output"].lower()
        assert "denied" in rejection and "interactive approval required" in rejection, receipt


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check(sys.argv[1])
    print("OK: Gemini receives the piped write_file approval denial without a write")
