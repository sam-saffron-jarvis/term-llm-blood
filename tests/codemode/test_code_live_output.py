#!/usr/bin/env python3
"""Live output is observable before completion, without publishing staged state."""

from cell_fixture import CellTurns, cell_receipt
from chat_driver import Chat


def call(call_id, name, **args):
    return {"calls": [(call_id, name, args)]}


turns = CellTurns([
    call("start", "spawn_script", code="""
         text('early'); store('done',true);
         for (let i=0;i<4;i++) await sleep(600);
         return 'late';""", max_wait=1),
    call("finish", "wait_script", cell_from="start", max_wait=4),
    call("cancel-start", "spawn_script", code="""
         text('before cancel'); store('cancelled',true);
         for (let i=0;i<8;i++) await sleep(700);
         return 'must not run';""", max_wait=1),
    call("cancel", "cancel_script", cell_from="cancel-start"),
    call("read", "spawn_script", code="return load('done') === true && load('cancelled') === undefined"),
    ["Live output checked."],
])

with Chat(args=("@developer", "--yolo"), turns=turns, gap=0, start=.02) as chat:
    turns.run = chat
    chat.send("See the early text before the cell completes.\r")
    chat.expect("Live output checked.", timeout=12)
    chat.read(.25)
    first, finish, second, cancelled, final = (
        cell_receipt(request["messages"][-1]["content"]) for request in chat.requests[1:]
    )
    assert first["status"] == "running" and first["output"] == "early", first
    assert not first["state_committed"] and first["max_wait"] == 1, first
    assert finish["status"] == "completed" and finish["output"] == "\nlate", finish
    assert finish["state_committed"] and finish["cell_id"] == first["cell_id"], finish
    assert second["status"] == "running" and second["output"] == "before cancel", second
    assert cancelled["status"] == "cancelled" and not cancelled["output"], cancelled
    assert not cancelled["state_committed"], cancelled
    assert final["status"] == "completed" and final["output"] == "true", final
    assert chat.quit() == 0, chat.text

print("OK: running cells emit text once without committing staged state; cancellation discards writes")
