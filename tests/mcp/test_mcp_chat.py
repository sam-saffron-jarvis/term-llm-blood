#!/usr/bin/env python3
"""Chat MCP approval and tool replay through the synthetic fixture:
python3 -B tests/mcp/test_mcp_chat.py ./term-llm.

A model-issued demo__add call must show an interactive Allow prompt with the
tool name and arguments before the fixture is invoked. Approving with y sends
the call once, replays a stable tool-call id, and returns the fixture's sum to
the model on the follow-up request.
"""

import json
from pathlib import Path
import tempfile
import time

from chat_driver import Chat


FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
CALL_ID = "c1"
PROMPT = "add"
FINAL = "Final OK"


def wait_requests(s, count, timeout=6):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def read_log(path):
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def check_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    # Both tools/list pages are exposed under the selected server's namespace.
    assert {"demo__add", "demo__echo", "demo__fail"} <= set(tools), tools
    schema = tools["demo__add"]["parameters"]
    assert schema.get("type") == "object", schema
    properties = schema.get("properties") or {}
    assert properties.get("a", {}).get("type") == "number", schema
    assert properties.get("b", {}).get("type") == "number", schema
    assert schema.get("required") == ["a", "b"], schema


def check():
    assert FIXTURE.is_file(), f"missing fixture helper: {FIXTURE}"
    with tempfile.TemporaryDirectory(prefix="mcp-chat-") as tmp:
        log = Path(tmp) / "mcp.log"
        config = json.dumps({
            "servers": {
                "demo": {
                    "command": "python3",
                    "args": [str(FIXTURE), str(log)],
                }
            }
        })
        args = ("--mcp", "demo", "--mcp-config", config)
        turns = [
            {"calls": [(CALL_ID, "demo__add", {"a": 35, "b": 7})]},
            [FINAL],
        ]
        with Chat(args=args, turns=turns, start=.08, gap=.06,
                  cols=80, rows=24, env=None, config_suffix="") as s:
            s.send(PROMPT + "\r")
            s.expect("Allow")
            s.expect("y/n")
            visible = s.text
            # The approval shows the exact tool and its arguments.
            assert "Allow demo__add?" in visible, visible[-900:]
            assert "Arguments:" in visible, visible[-900:]
            for token in ('"a"', '"b"', "35", "7"):
                assert token in visible, (token, visible[-900:])
            wait_requests(s, 1)
            check_schema(s.requests[0])
            # Nothing may reach the server before the user approves.
            assert not [
                record for record in read_log(log)
                if record.get("method") == "tools/call"
            ], read_log(log)

            s.send("y")
            s.expect(FINAL, timeout=8)
            wait_requests(s, 2)
            initial, followup = s.requests
            check_schema(followup)

            messages = followup["messages"]
            assert messages[:-2] == initial["messages"], messages
            assistant, result = messages[-2:]
            assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
            calls = assistant.get("tool_calls") or []
            assert len(calls) == 1, calls
            call = calls[0]
            assert call["id"] == CALL_ID, call
            assert call["type"] == "function", call
            assert call["function"]["name"] == "demo__add", call
            assert json.loads(call["function"]["arguments"]) == {"a": 35, "b": 7}, call
            # The same stable id links the assistant call and its tool result.
            assert result.get("tool_call_id") == CALL_ID, result
            assert result.get("content") == "42", result
            assert [m for m in messages if m.get("role") == "user"] == [
                {"role": "user", "content": PROMPT}
            ], messages

            # The fixture received exactly one add call with the approved args.
            deadline = time.monotonic() + 2
            calls_logged = []
            while time.monotonic() < deadline:
                calls_logged = [
                    record for record in read_log(log)
                    if record.get("method") == "tools/call"
                ]
                if calls_logged:
                    break
                time.sleep(.02)
            assert len(calls_logged) == 1, read_log(log)
            params = calls_logged[0].get("params", {})
            assert params.get("name") == "add", params
            assert params.get("arguments") == {"a": 35, "b": 7}, params
            assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: MCP chat approval shows args, approves y, and replays schema/result with stable id")
