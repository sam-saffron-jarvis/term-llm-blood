#!/usr/bin/env python3
"""Workspace grant lifecycle through the synthetic chat fixture:
python3 -B tests/tools/test_tools_workspace.py ./term-llm.

An approved manage_workspace grant for read on a temporary second folder lets
read_file read that folder without another prompt; after an approved revoke,
read_file must lose access to the same file.
"""

from pathlib import Path
import tempfile
import time

from chat_driver import Chat


FINAL = "Final OK"
PROMPT = "compare the reference folder"
SECRET = "workspace grant marker 8d41c2"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.text[-900:])


def function_tools(request):
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }


def tool_result(request, call_id):
    matches = [
        message for message in request["messages"]
        if message.get("role") == "tool" and message.get("tool_call_id") == call_id
    ]
    assert len(matches) == 1, (call_id, request["messages"])
    content = matches[0].get("content")
    assert isinstance(content, str), matches[0]
    return content


def prompt_args(text):
    # Approval rows are framed with "| " and wrapped at the terminal width.
    return "".join(ch for ch in text if not ch.isspace() and ch != "|")


def check():
    with tempfile.TemporaryDirectory(prefix="lt-ws-other-") as tmp:
        other = Path(tmp).resolve()
        note = other / "note.txt"
        note.write_text(SECRET + "\nsecond line\n", encoding="utf-8")
        root = str(other)
        grant = {"action": "grant", "path": root, "access": "read",
                 "reason": "reference folder"}
        read = {"path": str(note)}
        revoke = {"action": "revoke", "path": root}
        turns = [
            {"calls": [("c1", "manage_workspace", grant)]},
            {"calls": [("c2", "read_file", read)]},
            {"calls": [("c3", "manage_workspace", revoke)]},
            {"calls": [("c4", "read_file", read)]},
            [FINAL],
        ]
        with Chat(args=("--tools", "all"), turns=turns, start=.08, gap=.06,
                  cols=120, rows=30) as s:
            s.send(PROMPT + "\r")
            wait_requests(s, 1)

            # Both tools are exposed on the initial model request.
            tools = function_tools(s.requests[0])
            assert {"manage_workspace", "read_file"} <= set(tools), sorted(tools)
            schema = tools["manage_workspace"]["parameters"]
            assert schema["type"] == "object", schema
            action = schema["properties"]["action"]
            assert action["type"] == "string", action
            assert action["enum"] == ["grant", "revoke", "list"], action

            # Grant waits for explicit approval of the exact JSON arguments.
            s.expect("Allow manage_workspace?", timeout=8)
            start = s._offset
            s.expect("y/n", timeout=8)
            shown = prompt_args(s.text[start:])
            assert '"action":"grant"' in shown, s.text[-900:]
            assert f'"path":"{root}"' in shown, s.text[-900:]
            assert '"access":"read"' in shown, s.text[-900:]
            # Nothing was executed before the human approved.
            assert len(s.requests) == 1, len(s.requests)
            s.send("y")

            # The granted folder is readable without another prompt.
            s.expect("Allow manage_workspace?", timeout=8)
            start = s._offset
            s.expect("y/n", timeout=8)
            wait_requests(s, 3)
            shown = prompt_args(s.text[start:])
            assert '"action":"revoke"' in shown, s.text[-1200:]
            assert f'"path":"{root}"' in shown, s.text[-1200:]
            assert "Allow read_file?" not in s.text, s.text[-1200:]

            grant_result = tool_result(s.requests[1], "c1")
            assert "granted" in grant_result.lower(), grant_result
            read_result = tool_result(s.requests[2], "c2")
            assert SECRET in read_result, read_result
            assert "second line" in read_result, read_result

            s.send("y")
            s.expect(FINAL, timeout=10)
            wait_requests(s, 5)

            revoke_result = tool_result(s.requests[3], "c3")
            assert "revok" in revoke_result.lower(), revoke_result
            denied = tool_result(s.requests[4], "c4")
            assert SECRET not in denied, denied
            assert "second line" not in denied, denied
            assert denied.strip(), denied
            lowered = denied.lower()
            assert any(word in lowered for word in (
                "error", "denied", "permission", "outside", "not allowed",
                "allowed", "access", "workspace", "grant",
            )), denied
            assert "Allow read_file?" not in s.text, s.text[-1200:]

            s.expect_idle(timeout=6)
            assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: manage_workspace grant read enables read_file, revoke removes access")
