#!/usr/bin/env python3
"""Cancel a running spawn_script cell: python3 -B tests/codemode/test_code_cancel.py ./term-llm."""


from chat_driver import Chat
from cell_fixture import CellTurns, cell_receipt


FINAL = "Cancellation observed"
STAGED_KEY = "cancel_stage"


def tool_receipt(requests, index, call_id):
    messages = requests[index]["messages"]
    message = messages[-1]
    assert message.get("role") == "tool", (index, messages)
    assert message.get("tool_call_id") == call_id, (index, messages)
    assert isinstance(message.get("content"), str), (index, message)
    return cell_receipt(message["content"])


def main():
    turns = CellTurns([
        {"calls": [("c1", "spawn_script", {
            "code": f"store('{STAGED_KEY}', 'staged'); await sleep(900); return 'late'",
            "max_wait": 0,
        })]},
        {"calls": [("c2", "cancel_script", {"cell_from": "c1"})]},
        {"calls": [("c3", "spawn_script", {
            "code": "store('control', 'ok'); await sleep(950); return 'waited'",
        })]},
        {"calls": [("c4", "spawn_script", {
            "code": f"return JSON.stringify([load('control') ?? null, load('{STAGED_KEY}') ?? null])",
        })]},
        [FINAL],
    ])
    with Chat(args=("--tools", "spawn_script"), turns=turns, start=.02, gap=.01) as s:
        turns.run = s
        s.send("Run the cancellation check\r")
        s.expect(FINAL, timeout=10)
        assert len(s.requests) == 5, (len(s.requests), s.requests)

        names = {tool.get("function", {}).get("name") for tool in s.requests[0].get("tools", [])}
        assert {"spawn_script", "wait_script", "cancel_script"} <= names, names

        started = tool_receipt(s.requests, 1, "c1")
        assert started.get("status") == "running", started
        assert started["cell_id"], started

        cancelled = tool_receipt(s.requests, 2, "c2")
        assert cancelled.get("status") == "cancelled", cancelled
        assert cancelled["cell_id"] == started["cell_id"], cancelled

        # A completed cell commits its write and outlives the original sleep(900).
        barrier = tool_receipt(s.requests, 3, "c3")
        assert barrier.get("status") == "completed", barrier
        assert barrier.get("output", "").strip() == "waited", barrier

        checked = tool_receipt(s.requests, 4, "c4")
        assert checked.get("status") == "completed", checked
        # The control write committed; the cancelled cell's staged write did not.
        assert checked.get("output", "").strip() == '["ok",null]', checked

        status = s.quit()
        assert status == 0, (status, s.text[-900:])

    print("OK: cancelled spawn_script cell discards staged writes")


if __name__ == "__main__":
    main()
