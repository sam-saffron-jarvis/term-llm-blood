#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_tool_rows_mcp.py /absolute/path/to/term-llm.

The real chat executable runs under the offline PTY with the local stdio MCP
fixture selected through --mcp/--mcp-config. A model-issued demo__add call must
keep its existing interactive approval prompt with the exact arguments and must
not reach the fixture before y is entered. After approval the fixture runs once
and the completed turn keeps a persistent collapsed tool row with the full
namespaced tool name, without raw arguments or results. Ctrl+E reveals the
existing trace with those values and collapsing again hides them without any
tool replay. Only loopback inference and the local Python fixture are used.
"""

import json
from pathlib import Path
import sys
import tempfile

from chat_session_fixture import OfflineChat


FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
PYTHON = str(Path(sys.executable).absolute())
PROMPT = "Use the demo add tool for the required sum."
FINAL = "Sum complete from the fixture."
MCP_TOOL = "demo__add"
ARGS = {"a": 7351, "b": 8246}
TOTAL = "15597"
CALL_ID = "call-0"
HINT = "(CTRL+e to expand)"
RAW_TOKENS = (
    str(ARGS["a"]),
    str(ARGS["b"]),
    TOTAL,
    '"a"',
    '"b"',
    '{"a"',
    "Arguments:",
    "y/n",
)
TIMEOUT = 8


def read_log(path):
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def tool_calls(path):
    return [record for record in read_log(path)
            if record.get("method") == "tools/call"]


def check_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    # Both tools/list pages are exposed under the selected server namespace.
    assert {"demo__add", "demo__echo", "demo__fail"} <= set(tools), tools
    schema = tools["demo__add"]["parameters"]
    assert schema.get("type") == "object", schema
    properties = schema.get("properties") or {}
    assert properties.get("a", {}).get("type") == "number", schema
    assert properties.get("b", {}).get("type") == "number", schema
    assert schema.get("required") == ["a", "b"], schema


def check_tool_round(initial, followup):
    messages = followup["messages"]
    assert messages[:-2] == initial["messages"], messages
    assistant, result = messages[-2:]
    assert assistant["role"] == "assistant" and result["role"] == "tool", messages
    issued = assistant.get("tool_calls") or []
    assert len(issued) == 1, issued
    call = issued[0]
    assert call["id"] == CALL_ID, call
    assert call["type"] == "function", call
    assert call["function"]["name"] == MCP_TOOL, call
    assert json.loads(call["function"]["arguments"]) == ARGS, call
    assert result["tool_call_id"] == CALL_ID, result
    assert result["content"] == TOTAL, result
    assert [m for m in messages if m.get("role") == "user"] == [
        {"role": "user", "content": PROMPT}
    ], messages


def expect_approval(tty, log):
    tty.expect("y/n", timeout=TIMEOUT)
    screen = tty.screen()
    assert f"Allow {MCP_TOOL}?" in screen, screen
    assert "Arguments:" in screen, screen
    # The approval still displays the exact model arguments.
    for token in ('"a"', '"b"', str(ARGS["a"]), str(ARGS["b"])):
        assert token in screen, (token, screen)
    # Nothing reaches the MCP server before the user approves.
    assert tool_calls(log) == [], read_log(log)


def assert_collapsed(screen):
    # The prompt, the rendered answer and the full MCP tool identity persist.
    assert PROMPT in screen, screen
    assert FINAL in screen, screen
    rows = [line.strip() for line in screen.splitlines() if MCP_TOOL in line]
    assert len(rows) == 1, screen
    row = rows[0]
    assert row in (f"● {MCP_TOOL}", f"● {MCP_TOOL} {HINT}"), row
    assert screen.count(HINT) <= 1, screen
    # No raw approved arguments or fixture result outside the expanded trace.
    for token in RAW_TOKENS:
        assert token not in screen, (token, screen)


def check(binary, root):
    assert FIXTURE.is_file(), f"missing fixture: {FIXTURE}"
    assert Path(PYTHON).is_absolute(), PYTHON
    log = root / "mcp.log"
    config = json.dumps({
        "servers": {
            "demo": {
                "command": PYTHON,
                "args": [str(FIXTURE), str(log)],
            }
        }
    })
    with OfflineChat(binary, root, rows=30, cols=100) as fixture:
        fixture.tool(MCP_TOOL, ARGS)
        fixture.reply(FINAL)
        with fixture.launch("--mcp", "demo", "--mcp-config", config) as tty:
            tty.expect_idle(timeout=TIMEOUT)
            tty.send((PROMPT + "\r").encode())
            expect_approval(tty, log)
            initial = fixture.wait_request(0)
            check_schema(initial)
            assert initial["messages"][-1] == {"role": "user", "content": PROMPT}, \
                initial["messages"]

            tty.send(b"y")
            tty.expect(FINAL, timeout=TIMEOUT)
            tty.expect_idle(timeout=TIMEOUT)
            followup = fixture.wait_request(1)
            check_tool_round(initial, followup)
            assert len(fixture.requests) == 2, fixture.requests
            recorded = tool_calls(log)
            assert len(recorded) == 1, read_log(log)
            params = recorded[0].get("params", {})
            assert params.get("name") == "add", params
            assert params.get("arguments") == ARGS, params

            collapsed = tty.screen()
            assert_collapsed(collapsed)

            # Ctrl+E expands the existing details; it never replays the tool.
            tty.send(b"\x05")
            tty.expect("Details on", timeout=TIMEOUT)
            tty.expect("Output:", timeout=TIMEOUT)
            expanded = tty.screen()
            assert f"{MCP_TOOL} |" in expanded, expanded
            for token in (str(ARGS["a"]), str(ARGS["b"]), TOTAL):
                assert token in expanded, (token, expanded)
            assert f"● {MCP_TOOL}" in expanded, expanded
            assert HINT not in expanded, expanded
            assert len(fixture.requests) == 2, fixture.requests
            assert len(tool_calls(log)) == 1, read_log(log)

            # Collapsing returns to the compact row and hides raw data again.
            tty.send(b"\x05")
            tty.expect("Details off", timeout=TIMEOUT)
            recollapsed = tty.screen()
            assert_collapsed(recollapsed)
            assert len(fixture.requests) == 2, fixture.requests
            assert len(tool_calls(log)) == 1, read_log(log)

            tty.send(b"/quit\r")
        assert len(fixture.requests) == 2, fixture.requests
        assert len(tool_calls(log)) == 1, read_log(log)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory(prefix="a10-mcp-") as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp).resolve())
    print("OK: MCP approval stays exact, completed row shows only the full tool "
          "name, and Ctrl+E reveals raw args/result without replay")
