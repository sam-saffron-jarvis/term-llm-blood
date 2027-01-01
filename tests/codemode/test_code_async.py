#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_async.py ./term-llm."""


from chat_driver import Chat
from cell_fixture import CellTurns, cell_receipt


def receipt(request, tool_call_id):
    message = request["messages"][-1]
    assert message["role"] == "tool", message
    assert message["tool_call_id"] == tool_call_id, message
    return cell_receipt(message["content"])


turns = CellTurns([
    {"calls": [("c1", "spawn_script", {
        "code": "await sleep(160); return 6*7",
        "label": "slow arithmetic",
        "max_wait": 0,
    })]},
    {"calls": [("c2", "wait_script", {"cell_from": "c1", "max_wait": 5})]},
    ["Async arithmetic complete."],
])

with Chat(args=("--tools", "spawn_script"), turns=turns, gap=0) as s:
    turns.run = s
    s.send("Start async arithmetic.\r")
    s.expect("Async arithmetic complete.")
    assert len(s.requests) == 3, s.requests

    first = receipt(s.requests[1], "c1")
    assert first["status"] in ("yielded", "running"), first
    assert first["cell_id"], first
    assert not first.get("error"), first

    second = receipt(s.requests[2], "c2")
    assert second["status"] == "completed", second
    assert second["cell_id"] == first["cell_id"], second
    assert not second.get("error"), second
    assert second["output"].strip() == "42", second

    assert s.quit() == 0, s.text

print("OK: spawn_script yields and wait_script returns the eventual result")
