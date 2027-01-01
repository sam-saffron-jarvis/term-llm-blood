#!/usr/bin/env python3
"""Workspace grants govern bridge reads inside Code Mode cells:
python3 -B tests/codemode/test_read_bridge_workspace.py ./term-llm.

A synthetic temporary folder outside the chat cwd is granted read access
through the existing manage_workspace approval flow. A cell reads secret
content from it through the read-only Code Mode bridge. After a revoke, a cell already queued on that read (never serviced while its max_wait
was zero) and a fresh later cell must both be denied the revoked root.
"""

import json
from pathlib import Path
import tempfile
import time

from chat_driver import Chat
from cell_fixture import CellTurns, cell_receipt


FINAL = "Workspace bridge check complete"
PROMPT = "read the granted folder with code mode"
SECRET = "workspace secret 6b13d9"
DENIAL_HINTS = (
    "denied", "outside", "permitted", "workspace", "scope", "access",
    "revok", "not allowed",
)


def wait_requests(s, count, timeout=10):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.text[-1200:])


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


def tool_receipt(request, call_id):
    return cell_receipt(tool_result(request, call_id))


def prompt_args(text):
    # Approval rows are framed with "| " and wrapped at the terminal width.
    return "".join(ch for ch in text if not ch.isspace() and ch != "|")


def read_code(path):
    """Build a cell body reporting a bridge read or denial as JSON text."""
    path_literal = json.dumps(str(path))
    return (
        "try {\n"
        f"  const r = await tools.read_file({{path: {path_literal}}});\n"
        "  return JSON.stringify({resolved: true, isError: r.isError, "
        "timedOut: r.timedOut, text: r.text});\n"
        "} catch (e) {\n"
        "  return JSON.stringify({resolved: false, "
        "error: String((e && e.message) || e)});\n"
        "}\n"
    )


def parse_payload(receipt):
    output = receipt.get("output")
    assert isinstance(output, str), receipt
    try:
        payload = json.loads(output)
    except ValueError:
        raise AssertionError(("cell output is not JSON", receipt))
    assert isinstance(payload, dict), payload
    return payload


def assert_denied(receipt):
    output = receipt.get("output", "")
    assert SECRET not in output, receipt
    assert "second line" not in output, receipt
    payload = parse_payload(receipt)
    if payload.get("resolved"):
        assert payload.get("isError") is True, payload
        assert payload.get("timedOut") is False, payload
        detail = payload.get("text")
    else:
        detail = payload.get("error")
    assert isinstance(detail, str) and detail.strip(), payload
    lowered = detail.lower()
    assert "unknown_tool" not in lowered, payload
    assert any(hint in lowered for hint in DENIAL_HINTS), payload


def check():
    with tempfile.TemporaryDirectory(prefix="ws-") as tmp:
        other = Path(tmp).resolve()
        note = other / "note.txt"
        note.write_text(SECRET + "\nsecond line\n", encoding="utf-8")
        root = str(other)
        body = read_code(note)
        grant = {"action": "grant", "path": root, "access": "read",
                 "reason": "synthetic reference folder"}
        revoke = {"action": "revoke", "path": root}
        turns = CellTurns([
            {"calls": [("c1", "manage_workspace", grant)]},
            {"calls": [("c2", "spawn_script",
                        {"code": body, "label": "granted read"})]},
            {"calls": [("c3", "spawn_script",
                        {"code": body, "label": "queued read", "max_wait": 0})]},
            {"calls": [("c4", "manage_workspace", revoke)]},
            {"calls": [("c5", "wait_script", {"cell_from": "c3", "max_wait": 5})]},
            {"calls": [("c6", "spawn_script",
                        {"code": body, "label": "revoked read"})]},
            [FINAL],
        ])
        with Chat(args=("--tools", "spawn_script,read_file,manage_workspace"),
                  turns=turns, start=.02, gap=0, cols=120, rows=30) as s:
            turns.run = s
            s.send(PROMPT + "\r")
            wait_requests(s, 1)

            tools = function_tools(s.requests[0])
            assert {"manage_workspace", "read_file", "spawn_script"} <= set(tools), sorted(tools)
            schema = tools["manage_workspace"]["parameters"]
            assert schema["type"] == "object", schema
            assert schema["properties"]["action"]["enum"] == [
                "grant", "revoke", "list"
            ], schema

            # Grant is approved through the existing PTY confirmation flow.
            s.expect("Allow manage_workspace?", timeout=8)
            start = s._offset
            s.expect("y/n", timeout=8)
            shown = prompt_args(s.text[start:])
            assert '"action":"grant"' in shown, s.text[-1200:]
            assert f'"path":"{root}"' in shown, s.text[-1200:]
            assert '"access":"read"' in shown, s.text[-1200:]
            assert len(s.requests) == 1, len(s.requests)
            s.send("y")

            # c1 granted the root, c2 read inside it, c3 queued a read unserviced.
            wait_requests(s, 4)
            grant_result = tool_result(s.requests[1], "c1")
            assert "grant" in grant_result.lower(), grant_result
            assert root in grant_result, grant_result

            read_receipt = tool_receipt(s.requests[2], "c2")
            assert read_receipt["status"] == "completed", read_receipt
            assert not read_receipt.get("error"), read_receipt
            payload = parse_payload(read_receipt)
            assert payload.get("resolved") is True, payload
            assert payload.get("isError") is False, payload
            assert payload.get("timedOut") is False, payload
            text = payload.get("text")
            assert isinstance(text, str), payload
            assert SECRET in text, payload
            assert "second line" in text, payload

            queued = tool_receipt(s.requests[3], "c3")
            assert queued["status"] in ("running", "yielded"), queued
            assert queued["cell_id"], queued
            assert not queued.get("output"), queued
            assert not queued.get("error"), queued

            # Go's RevokeWorkspace removes authority without an approval.
            wait_requests(s, 7)
            assert s.text.count("Allow manage_workspace?") == 1, s.text[-1200:]
            revoke_result = tool_result(s.requests[4], "c4")
            assert "revok" in revoke_result.lower(), revoke_result
            assert root in revoke_result, revoke_result

            waited = tool_receipt(s.requests[5], "c5")
            assert waited["status"] == "completed", waited
            assert waited["cell_id"] == queued["cell_id"], waited
            assert_denied(waited)

            later = tool_receipt(s.requests[6], "c6")
            assert later["status"] == "completed", later
            assert_denied(later)

            s.expect(FINAL, timeout=10)
            assert "Allow read_file?" not in s.text, s.text[-1200:]
            assert len(s.requests) == 7, len(s.requests)
            assert s.quit() == 0, s.text[-900:]


def check_denied_grant():
    with tempfile.TemporaryDirectory(prefix="ws-denied-") as tmp:
        root = Path(tmp).resolve()
        note = root / "note.txt"
        note.write_text(SECRET + "\nsecond line\n", encoding="utf-8")
        turns = [
            {"calls": [("d1", "manage_workspace", {"action": "grant", "path": str(root),
                                                    "access": "read", "reason": "synthetic reference"})]},
            {"calls": [("d2", "spawn_script", {"code": read_code(note)})]},
            [FINAL],
        ]
        with Chat(args=("--no-search", "--tools", "spawn_script,read_file,manage_workspace"),
                  turns=turns, start=.02, gap=0, cols=120, rows=30) as s:
            s.send(PROMPT + "\r")
            s.expect("Allow manage_workspace?", timeout=8)
            s.expect("y/n", timeout=8)
            assert len(s.requests) == 1, s.requests
            s.send("n")
            s.expect(FINAL, timeout=10)
            wait_requests(s, 3)
            assert "denied" in tool_result(s.requests[1], "d1").lower()
            assert_denied(tool_receipt(s.requests[2], "d2"))
            assert SECRET not in json.dumps(s.requests)
            assert SECRET not in s.text
            assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    check_denied_grant()
    print("OK: bridge reads follow approved workspace grant, revoke and queued denial")
