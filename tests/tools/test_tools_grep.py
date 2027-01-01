#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_grep.py ./term-llm.

Chat grep regression: include/exclude glob filters, files_with_matches output,
and a symlink pointing outside the working directory must never be followed.
"""

import json
import os
import tempfile
from pathlib import Path

from chat_driver import Chat


FINAL = "Final OK"


def tool_result(request, call_id):
    messages = request["messages"]
    for index, message in enumerate(messages):
        if message.get("role") != "assistant":
            continue
        calls = message.get("tool_calls") or []
        if not any(call.get("id") == call_id for call in calls):
            continue
        result = messages[index + 1]
        assert result.get("role") == "tool", messages
        assert result.get("tool_call_id") == call_id, messages
        content = result.get("content", "")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        assert isinstance(content, str), content
        return content
    raise AssertionError(("missing tool result", call_id, messages))


with tempfile.TemporaryDirectory(prefix="grep-outside-") as outside_dir:
    outside = Path(outside_dir)
    outside_file = outside / "outside.py"
    outside_file.write_text("OUTSIDE_ONLY_40 needle\n", encoding="utf-8")

    with Chat(
        args=("--tools", "grep"),
        turns=[
            {"calls": [("c1", "grep", {"pattern": "needle", "include": "*.py"})]},
            {"calls": [("c2", "grep", {"pattern": "needle", "exclude": "*.py"})]},
            {
                "calls": [
                    (
                        "c3",
                        "grep",
                        {"pattern": "needle", "files_with_matches": True},
                    )
                ]
            },
            [FINAL],
        ],
        gap=0,
    ) as s:
        (s.root / "keep").mkdir()
        (s.root / "vendor").mkdir()
        (s.root / "keep" / "a.py").write_text(
            "ALPHA_ONLY_11 needle here\n", encoding="utf-8"
        )
        (s.root / "keep" / "b.txt").write_text(
            "BETA_ONLY_22 needle here\n", encoding="utf-8"
        )
        (s.root / "vendor" / "c.py").write_text(
            "GAMMA_ONLY_33 needle here\n", encoding="utf-8"
        )
        # A symlink inside the workspace must not expose outside content.
        os.symlink(outside_file, s.root / "keep" / "link.py")

        s.send("search the workspace\r")
        s.expect(FINAL)
        assert len(s.requests) == 4, s.requests
        initial = s.requests[0]
        tools = {
            entry["function"]["name"]: entry["function"]
            for entry in initial.get("tools", [])
            if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
        }
        assert "grep" in tools, tools
        assert "pattern" in tools["grep"]["parameters"].get("required", []), tools["grep"]

        included = tool_result(s.requests[1], "c1")
        assert "a.py" in included, included
        assert "ALPHA_ONLY_11" in included, included
        assert "c.py" in included, included
        assert "GAMMA_ONLY_33" in included, included
        assert "b.txt" not in included and "BETA_ONLY_22" not in included, included
        assert "link.py" not in included and "OUTSIDE_ONLY_40" not in included, included
        assert str(outside_file) not in included, included

        excluded = tool_result(s.requests[2], "c2")
        assert "b.txt" in excluded, excluded
        assert "BETA_ONLY_22" in excluded, excluded
        assert "a.py" not in excluded and "ALPHA_ONLY_11" not in excluded, excluded
        assert "c.py" not in excluded and "GAMMA_ONLY_33" not in excluded, excluded
        assert "link.py" not in excluded and "OUTSIDE_ONLY_40" not in excluded, excluded

        filenames = tool_result(s.requests[3], "c3")
        for name in ("a.py", "b.txt", "c.py"):
            assert name in filenames, filenames
        for token in (
            "needle",
            "ALPHA_ONLY_11",
            "BETA_ONLY_22",
            "GAMMA_ONLY_33",
            "link.py",
            "OUTSIDE_ONLY_40",
        ):
            assert token not in filenames, (token, filenames)

        # The tool call is replayed to the model with a stable id.
        followup = s.requests[-1]
        assistant = followup["messages"][-2]
        assert assistant["role"] == "assistant", assistant
        last_call = assistant["tool_calls"][0]
        assert last_call["id"] == "c3", last_call
        assert json.loads(last_call["function"]["arguments"])["files_with_matches"] is True

        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text

print("OK: grep honors include/exclude, files_with_matches, and ignores outside symlinks")
