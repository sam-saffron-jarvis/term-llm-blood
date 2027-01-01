#!/usr/bin/env python3
"""Chat mixed local tools and MCP regression through the synthetic fixture:
python3 -B tests/tools/test_tools_mcp.py ./term-llm.

Selecting --tools glob together with --mcp demo must advertise both glob and
the namespaced MCP tools in one catalog. When the model calls glob and
demo__add in the same turn, glob runs as an auto-read scoped to the chat cwd
without a prompt, while demo__add must show an interactive Allow prompt with
its exact arguments before the fixture is invoked. Approving with y sends the
MCP call once, replays both stable tool-call ids and results to the model, and
the turn finishes normally.
"""

import json
import os
from pathlib import Path
import tempfile
import time

from chat_driver import Chat


FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
MCP_TOOLS = ("demo__add", "demo__echo", "demo__fail")
PROMPT = "List the text files and add 35 and 7."
GLOB_ARGS = {"pattern": "**/*.txt"}
ADD_ARGS = {"a": 35, "b": 7}
FINAL = "Final OK"


def wait_requests(s, count, timeout=8):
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


def function_tools(request):
    names = [
        entry["function"]["name"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    ]
    assert len(names) == len(set(names)), names
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }


def check_schema(request):
    tools = function_tools(request)
    # The local glob tool and every demo MCP tool share one catalog.
    assert "glob" in tools, sorted(tools)
    assert set(MCP_TOOLS) <= set(tools), sorted(tools)

    schema = tools["glob"]["parameters"]
    assert schema.get("type") == "object", schema
    assert schema.get("required") == ["pattern"], schema
    properties = schema.get("properties") or {}
    assert properties.get("pattern", {}).get("type") == "string", schema
    assert properties.get("path", {}).get("type") == "string", schema

    # Both tools/list pages are exposed under the selected server's namespace.
    add = tools["demo__add"]["parameters"]
    assert add.get("type") == "object", add
    properties = add.get("properties") or {}
    assert properties.get("a", {}).get("type") == "number", add
    assert properties.get("b", {}).get("type") == "number", add
    assert add.get("required") == ["a", "b"], add


def tool_content(value):
    if isinstance(value, list):
        return "".join(
            part.get("text", "") for part in value if isinstance(part, dict)
        )
    return value


def check():
    assert FIXTURE.is_file(), f"missing fixture helper: {FIXTURE}"
    with tempfile.TemporaryDirectory(prefix="mcp-mixed-") as tmp, \
            tempfile.TemporaryDirectory(prefix="mcp-outside-") as outside_tmp:
        outside = Path(outside_tmp)
        (outside / "escaped.txt").write_text("outside", encoding="utf-8")
        log = Path(tmp) / "demo.jsonl"
        config = json.dumps({
            "mcpServers": {
                "demo": {
                    "command": "python3",
                    "args": [str(FIXTURE), str(log)],
                }
            }
        })
        args = ("--tools", "glob", "--mcp", "demo", "--mcp-config", config)
        turns = [
            {"calls": [
                ("g1", "glob", GLOB_ARGS),
                ("m1", "demo__add", ADD_ARGS),
            ]},
            [FINAL],
        ]
        with Chat(args=args, turns=turns, start=.08, gap=.06,
                  cols=100, rows=30, env=None, config_suffix="") as s:
            root = Path(s.root)
            (root / "nested").mkdir()
            (root / "alpha.txt").write_text("alpha", encoding="utf-8")
            (root / "nested" / "beta.txt").write_text("beta", encoding="utf-8")
            (root / "trap.json").write_text("trap", encoding="utf-8")
            os.symlink(outside, root / "escape")

            s.send(PROMPT + "\r")
            s.expect("Allow")
            s.expect("y/n")
            visible = s.text
            # The MCP approval shows the exact tool and its arguments.
            assert "Allow demo__add?" in visible, visible[-1200:]
            assert "Arguments:" in visible, visible[-1200:]
            for token in ('"a"', '"b"', "35", "7"):
                assert token in visible, (token, visible[-1200:])
            # Glob is an auto-read tool: only the MCP call asks for approval.
            assert "Allow glob?" not in visible, visible[-1200:]

            wait_requests(s, 1)
            initial = s.requests[0]
            check_schema(initial)
            assert initial["messages"][-1] == {
                "role": "user", "content": PROMPT
            }, initial["messages"]

            # Nothing may reach the MCP server before the user approves, and
            # the turn must stay paused rather than completing without it.
            s.read(.25)
            assert len(s.requests) == 1, (len(s.requests), s.requests, s.text[-900:])
            assert not [
                record for record in read_log(log)
                if record.get("method") == "tools/call"
            ], read_log(log)

            s.send("y")
            s.expect(FINAL, timeout=10)
            wait_requests(s, 2)
            followup = s.requests[1]
            check_schema(followup)

            messages = followup["messages"]
            original = initial["messages"]
            assert messages[:len(original)] == original, messages
            replayed = messages[len(original):]
            assert len(replayed) == 3, replayed
            assistant, first_result, second_result = replayed
            assert assistant.get("role") == "assistant", replayed
            calls = {
                call["id"]: call for call in (assistant.get("tool_calls") or [])
            }
            assert set(calls) == {"g1", "m1"}, assistant
            for call_id, name, expected in (
                ("g1", "glob", GLOB_ARGS),
                ("m1", "demo__add", ADD_ARGS),
            ):
                call = calls[call_id]
                assert call.get("type") == "function", call
                assert call["function"]["name"] == name, call
                assert json.loads(call["function"]["arguments"]) == expected, call
            results = {}
            for result in (first_result, second_result):
                assert result.get("role") == "tool", replayed
                call_id = result.get("tool_call_id")
                assert call_id in ("g1", "m1"), replayed
                assert call_id not in results, replayed
                results[call_id] = tool_content(result.get("content"))
            assert set(results) == {"g1", "m1"}, replayed

            # Glob ran from the chat cwd and stayed scoped to regular matches.
            globbed = results["g1"]
            assert isinstance(globbed, str), globbed
            for token in ("alpha.txt", "nested/beta.txt"):
                assert token in globbed, (token, globbed)
            for trap in ("trap.json", "escaped.txt", str(outside), "escape/"):
                assert trap not in globbed, (trap, globbed)

            # The fixture's sum is replayed under the stable MCP call id.
            assert results["m1"] == "42", results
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
            assert params.get("arguments") == ADD_ARGS, params
            s.expect_idle(timeout=6)
            assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat glob and MCP tools share catalog, glob auto-reads, MCP confirms, both replay")
