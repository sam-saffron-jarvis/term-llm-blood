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
        os.utime(s.root / "keep" / "a.py", (200, 200))
        os.utime(s.root / "vendor" / "c.py", (100, 100))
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
        assert included.index("keep/a.py") < included.index("vendor/c.py"), included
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


def check_go_output():
    """Exact plain output from pinned Go grep_test.go and the grep-output scenario."""
    from ask_driver import Ask, tool

    fixtures = {
        "sample.go": "before\nneedle\nbridge\nneedle\nafter\n",
        "multiline.txt": "before\nfirst line\nSECOND_LINE\nafter\n",
        "ignored.go": "needle\n",
        ".ignore": "ignored.go\n",
        ".hidden.md": "needle\n",
        ".ssh/secret.txt": "needle\n",
        "option.txt": "--follow\n",
        "long.txt": "needle " + "é" * 120 + " \t\n",
        "context.txt": "".join(f"line {i}\n" for i in range(1, 20)) + "unique\n",
        "dense.txt": ("needle\n" + "gap\n" * 3) * 13,
    }
    calls = [
        ("group", dict(pattern="needle", path="sample.go", context_lines=1)),
        ("limit", dict(pattern="needle", path="sample.go", context_lines=1, max_results=1)),
        ("limit_context", dict(pattern="needle", path="sample.go", max_results=1)),
        ("files", dict(pattern="needle", path="sample.go", files_with_matches=True, max_results=1)),
        ("multi", dict(pattern=r"first line\nSECOND_LINE", path="multiline.txt", multiline=True)),
        ("no_multi", dict(pattern=r"first line\nSECOND_LINE", path="multiline.txt")),
        ("type", dict(pattern="needle", type="go", context_lines=1)),
        ("hidden", dict(pattern="needle", include="*.md")),
        ("protected", dict(pattern="needle", path=".ssh")),
        ("option", dict(pattern="--follow", path="option.txt")),
        ("long", dict(pattern="needle", path="long.txt")),
        ("context", dict(pattern="unique", path="context.txt", context_lines=0)),
        ("dense", dict(pattern="needle", path="dense.txt", context_lines=1)),
        ("empty", dict(pattern="")),
        ("invalid", dict(pattern="[")),
        ("unknown_type", dict(pattern="needle", type="not-a-file-type", path="sample.go")),
    ]
    with Ask(
        args=("--tools", "grep"),
        question="Search the test fixtures.",
        files=fixtures,
        turns=[
            [tool(id=cid, name="grep", arguments=json.dumps(args), index=i)
             for i, (cid, args) in enumerate(calls)],
            [FINAL],
        ],
        gap=0,
    ) as s:
        assert s.finish(timeout=15) == 0, (s.stdout, s.stderr)
        messages = s.requests[1]["messages"]
        output = {m["tool_call_id"]: m["content"] for m in messages if m.get("role") == "tool"}
        base = f"[paths relative to: {Path(s.root).resolve()}]\n"
        header = "1 match in 1 file\n\nsample.go (1 match):\n"
        merged = base + header + "  1: before\n> 2: needle\n  3: bridge\n> 4: needle\n  5: after\n"
        assert output["group"] == merged, output
        assert output["type"] == merged, output
        assert output["limit"] == (base + header + "  1: before\n> 2: needle\n  3: bridge\n\n"
                                   "[Results truncated at limit]"), output
        assert output["limit_context"] == (
            base + header + "  1: before\n> 2: needle\n  3: bridge\n  4: needle\n  5: after\n\n"
            "[Results truncated at limit]"
        ), output
        assert output["files"] == base + "sample.go", output
        assert output["multi"] == (base + "1 match in 1 file\n\nmultiline.txt (1 match):\n"
                                    "  1: before\n> 2: first line\nSECOND_LINE\n  4: after\n"), output
        assert output["no_multi"] == "No matches found.", output
        assert output["hidden"] == base + "1 match in 1 file\n\n.hidden.md (1 match):\n> 1: needle\n", output
        assert "secret.txt" not in output["protected"] and "needle" not in output["protected"], output
        assert "> 1: --follow\n" in output["option"], output
        assert output["long"].endswith("> 1: needle " + "é" * 112 + "…\n"), output
        assert "  1: line 1\n" in output["context"] and "> 20: unique\n" in output["context"], output
        assert "13 matches in 1 file\n" in output["dense"], output
        assert output["dense"].count("  …\n") == 9 and "[+3 more — narrow your search]" in output["dense"], output
        assert "Error [INVALID_PARAMS]: pattern is required" in output["empty"], output
        assert output["unknown_type"] == (
            base + "2 matches in 1 file\n\nsample.go (2 matches):\n"
            "  1: before\n> 2: needle\n  3: bridge\n  4: needle\n  …\n"
            "  2: needle\n  3: bridge\n> 4: needle\n  5: after\n"
        ), output
        assert "invalid regex pattern: error parsing regexp: missing closing ]: `[`" in output["invalid"], output


check_go_output()
print("OK: grep matches Go grouping, relative paths, context, limits, and regex diagnostics")
