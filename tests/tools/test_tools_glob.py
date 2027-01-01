#!/usr/bin/env python3
"""Chat glob regression for nested patterns, path, extensions, and symlinks:
python3 -B tests/tools/test_tools_glob.py ./term-llm.

The model issues auto-read glob calls from the chat cwd. A nested **/*.txt
search and an explicit subdirectory path must return only matching regular
files, ignore wrong-extension traps, and never traverse a symlinked directory
outside the workspace.
"""

import json
import os
from pathlib import Path
import tempfile
import time

from chat_driver import Chat


FINAL = "Final OK"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def check_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    assert "glob" in tools, tools
    schema = tools["glob"]["parameters"]
    assert schema.get("type") == "object", schema
    assert schema.get("required") == ["pattern"], schema
    props = schema.get("properties") or {}
    assert props.get("pattern", {}).get("type") == "string", schema
    assert props.get("path", {}).get("type") == "string", schema


def tool_results(request):
    results = {}
    for message in request.get("messages", []):
        if message.get("role") == "tool":
            results[message.get("tool_call_id")] = message.get("content", "")
    return results


def check():
    with tempfile.TemporaryDirectory(prefix="glob-outside-") as outside_tmp:
        outside = Path(outside_tmp)
        (outside / "escaped.txt").write_text("outside", encoding="utf-8")

        turns = [
            {"calls": [
                ("g1", "glob", {"pattern": "**/*.txt", "path": "sub"}),
                ("g2", "glob", {"pattern": "**/*.txt"}),
            ]},
            [FINAL],
        ]
        with Chat(args=("--tools", "glob"), turns=turns, start=.07, gap=.05,
                  cols=100, rows=30) as s:
            root = Path(s.root)
            sub = root / "sub"
            deep = sub / "deep"
            deep.mkdir(parents=True)
            (root / "root.txt").write_text("root", encoding="utf-8")
            (root / "trap.json").write_text("trap", encoding="utf-8")
            (sub / "a.txt").write_text("a", encoding="utf-8")
            (sub / "trap.log").write_text("trap", encoding="utf-8")
            (deep / "b.txt").write_text("b", encoding="utf-8")
            (deep / "trap.md").write_text("trap", encoding="utf-8")
            (deep / "wrong.txt.bak").write_text("trap", encoding="utf-8")
            os.symlink(outside, root / "escape")

            s.send("find text files\r")
            s.expect(FINAL, timeout=8)
            wait_requests(s, 2)
            first, followup = s.requests
            check_schema(first)
            # Glob is an auto-read tool: no approval prompt should appear.
            assert "Allow glob?" not in s.text, s.text[-900:]

            results = tool_results(followup)
            scoped = results.get("g1")
            nested = results.get("g2")
            assert scoped is not None and nested is not None, followup.get("messages")

            # Explicit path keeps matches under sub/ and includes nested files.
            for token in ("sub/a.txt", "sub/deep/b.txt"):
                assert token in scoped, (token, scoped)
            assert "root.txt" not in scoped, scoped
            for trap in ("trap.md", "trap.log", "wrong.txt.bak", "escaped.txt"):
                assert trap not in scoped, (trap, scoped)

            # Recursive cwd pattern finds root and nested matches only.
            for token in ("root.txt", "sub/a.txt", "sub/deep/b.txt"):
                assert token in nested, (token, nested)
            for trap in ("trap.md", "trap.log", "trap.json", "wrong.txt.bak",
                         "escaped.txt"):
                assert trap not in nested, (trap, nested)

            # The symlinked directory must not have been traversed.
            for token in (str(outside), "escape/"):
                assert token not in scoped and token not in nested, (
                    token, scoped, nested)
            s.expect_idle(timeout=6)
            assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat glob path/nested extraction skips traps and symlink escapes")
