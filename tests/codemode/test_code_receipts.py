#!/usr/bin/env python3
"""Check the provider-visible cell envelope against the pinned Go contract."""

import json
import re

from ask_driver import Ask, tool
from cell_fixture import CellTurns
from chat_driver import Chat


def call(id_, name, **arguments):
    return [tool(id_, name, json.dumps(arguments))]


def result(request, tool_id):
    msg = next(m for m in request["messages"]
               if m["role"] == "tool" and m["tool_call_id"] == tool_id)
    output, envelope = msg["content"].rsplit("\n", 1)
    receipt = json.loads(envelope)
    assert receipt["tool_call_id"] == tool_id, receipt
    assert "output" not in receipt, receipt
    return output, receipt


turns = [
    call("start", "spawn_script", label="  read\t fixture  ", max_output_tokens=1,
         code="await tools.read_file({path:'private-argument.txt'}); "
              "store('k', {n:1}); return '雪abcd';"),
    call("default", "spawn_script", label="@invalid", max_output_tokens=0,
         code="return load('k')"),
    call("bad", "spawn_script", code="store('k', 2); throw Error('boom');"),
    call("unknown", "wait_script", cell_id="expired-cell", max_wait=0),
    ["Receipt checks finished."],
]

with Ask(args=("--tools", "spawn_script,read_file", "--yolo"), turns=turns,
         files={"private-argument.txt": "private-content\n"}, start=0, gap=0) as session:
    assert session.finish() == 0, session.stderr
    assert len(session.requests) == len(turns), session.requests
    output, receipt = result(session.requests[1], "start")
    assert output == "雪a", output
    assert receipt["status"] == "completed" and receipt["state_committed"], receipt
    assert receipt["state_bytes"] == len('{"k":{"n":1}}'), receipt
    assert receipt["label"] == "read fixture" and receipt["max_wait"] == 60, receipt
    assert receipt["max_output_tokens"] == 1, receipt
    assert receipt["output_limited"] and receipt["has_more_output"], receipt
    assert re.fullmatch(r"s[0-9abcdefghjkmnpqrstvwxyz]{4}", receipt["cell_id"]), receipt
    nested, = receipt["calls"]
    assert re.fullmatch(r"call_[A-Z2-7]{26}", nested["call_id"]), nested
    assert nested == dict(call_id=nested["call_id"], name="read_file",
                          status="completed", outcome="completed"), nested
    assert "private-argument.txt" not in json.dumps(receipt), receipt
    assert "private-content" not in output, output

    output, default = result(session.requests[2], "default")
    assert json.loads(output) == {"n": 1}, output
    assert default["max_output_tokens"] == 10000 and "label" not in default, default
    assert default["cell_id"] != receipt["cell_id"], default

    output, bad = result(session.requests[3], "bad")
    assert not output and not bad["state_committed"], bad
    assert bad["status"] == "failed" and bad["error_code"] == "script_error", bad
    assert "boom" in bad["error"], bad

    output, unknown = result(session.requests[4], "unknown")
    assert not output and not unknown["state_committed"], unknown
    assert unknown["status"] == "unknown" and unknown["error_code"] == "unknown_cell", unknown
    assert unknown["cell_id"] == "expired-cell", unknown

chat_turns = CellTurns([
    {"calls": [("spawn", "spawn_script", {
        "code": "await tools.read_file({path:'chat-receipt.txt'}); return '雪abcd';",
        "max_output_tokens": 1,
    })]},
    {"calls": [("wait", "wait_script", {"cell_from": "spawn", "max_wait": 0, "max_output_tokens": 1})]},
    {"calls": [("cancel", "cancel_script", {"cell_from": "spawn"})]},
    ["Chat receipt checks finished."],
])
with Chat(args=("@developer", "--yolo"), turns=chat_turns, start=.02, gap=0) as chat:
    chat_turns.run = chat
    (chat.root / "chat-receipt.txt").write_text("chat fixture\n")
    chat.send("Read once and observe the receipt in pages.\r")
    chat.expect("Chat receipt checks finished.")
    chat.read(.25)  # Let both renderers accept input after painting the final text.
    output, first = result(chat.requests[1], "spawn")
    rest, second = result(chat.requests[2], "wait")
    last, third = result(chat.requests[3], "cancel")
    assert output == "雪a" and rest == "bcd" and not last, (output, rest, last)
    assert len(first["calls"]) == 1 and first["calls"][0]["name"] == "read_file", first
    assert first["has_more_output"] and not second.get("has_more_output"), (first, second)
    assert all(r["cell_id"] == first["cell_id"] and r["status"] == "completed"
               for r in (second, third)), (second, third)
    assert not second.get("calls") and not third.get("calls"), (second, third)
    assert chat.quit() == 0, chat.text

print("OK: ask and chat project Go-style receipts without replaying text or audit")
