#!/usr/bin/env python3
"""Port Go's output pagination, bounded retention, and non-destructive cancel cases."""

from chat_driver import Chat
from cell_fixture import CellTurns, cell_receipt


def call(call_id, name, **arguments):
    return {"calls": [(call_id, name, arguments)]}


def receipt(request):
    message = request["messages"][-1]
    assert message["role"] == "tool", message
    return cell_receipt(message["content"])


turns = CellTurns([call("start", "spawn_script", code="return '雪abcd'", max_output_tokens=1)])
turns.extend(call(f"drain{i}", "spawn_script", code="return 'drained'") for i in range(8))
turns.extend([
    call("expired", "wait_script", cell_from="drain0", max_wait=0),
    call("next", "wait_script", cell_from="start", max_wait=0, max_output_tokens=1),
    call("cancel-completed", "cancel_script", cell_from="start"),
    call("drained", "wait_script", cell_from="start", max_wait=0),
    ["Terminal receipt checks finished."],
])

with Chat(args=("--tools", "spawn_script"), turns=turns, gap=0) as s:
    turns.run = s
    s.send("Check terminal script receipts.\r")
    s.expect("Terminal receipt checks finished.", timeout=20)
    assert len(s.requests) == len(turns), len(s.requests)
    observations = [receipt(request) for request in s.requests[1:]]

    start = observations[0]
    assert start["status"] == "completed" and start["output"] == "雪a", start
    assert start["output_limited"] and start["has_more_output"], start
    assert all(r["status"] == "completed" for r in observations[1:9]), observations
    expired, next_page, cancelled, drained = observations[9:]
    assert expired["status"] == "unknown", expired
    assert next_page["status"] == "completed" and next_page["output"] == "bcd", next_page
    assert not next_page.get("has_more_output"), next_page
    assert cancelled["status"] == "completed" and not cancelled.get("output"), cancelled
    assert drained["status"] == "completed" and not drained.get("output"), drained
    assert s.quit() == 0, s.text

print("OK: terminal cells keep unread UTF-8 output and retain drained receipts")
