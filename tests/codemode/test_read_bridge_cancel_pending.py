#!/usr/bin/env python3
"""Cancel a cell whose Code Mode read is still pending: python3 -B tests/codemode/test_read_bridge_cancel_pending.py ./term-llm.

spawn_script with max_wait:0 starts a cell but must not service its queued
read_file call. Cancelling before any positive wait therefore discards the
cell before its staged write can commit. The second half contrasts this with
a positive wait_script that services the same queued read and commits once.
"""

import json

from chat_driver import Chat
from cell_fixture import CellTurns, cell_receipt


FIXTURE = "pending-read.txt"
MARKER = "PENDING-READ-MARKER"
CANCELLED_KEY = "cancelled_stage"
COMMITTED_KEY = "committed_stage"
FINAL = "Pending read cancellation checked"


def read_then_stage(key):
    return (
        f"const r = await tools.read_file({{path: '{FIXTURE}'}});"
        f"store('{key}', r.text);"
        "return !r.isError && r.text.trim().length > 0 ? 'read-ok' : 'read-miss';"
    )


def tool_receipt(requests, index, call_id):
    messages = requests[index]["messages"]
    message = messages[-1]
    assert message.get("role") == "tool", (index, messages)
    assert message.get("tool_call_id") == call_id, (index, messages)
    assert isinstance(message.get("content"), str), (index, message)
    return cell_receipt(message["content"])


def check():
    turns = CellTurns([
        # Start a read cell without giving the host any positive wait time.
        {"calls": [("spawn-cancel", "spawn_script", {
            "code": read_then_stage(CANCELLED_KEY),
            "max_wait": 0,
        })]},
        # Cancel immediately, before any wait can service the queued read.
        {"calls": [("cancel-pending", "cancel_script", {"cell_from": "spawn-cancel"})]},
        # A pure cell proves the cancelled cell staged nothing committed.
        {"calls": [("check-cancelled", "spawn_script", {
            "code": f"return JSON.stringify(load('{CANCELLED_KEY}') ?? null)",
            "max_wait": 5,
        })]},
        # Control: queue the same kind of read, then service it with a positive wait.
        {"calls": [("spawn-commit", "spawn_script", {
            "code": read_then_stage(COMMITTED_KEY),
            "max_wait": 0,
        })]},
        {"calls": [("wait-commit", "wait_script", {
            "cell_from": "spawn-commit",
            "max_wait": 5,
        })]},
        {"calls": [("check-committed", "spawn_script", {
            "code": (
                f"return JSON.stringify([load('{CANCELLED_KEY}') ?? null, "
                f"load('{COMMITTED_KEY}') ?? null])"
            ),
            "max_wait": 5,
        })]},
        [FINAL],
    ])

    with Chat(args=("--tools", "spawn_script,read_file"), turns=turns,
              start=.02, gap=0) as s:
        (s.root / FIXTURE).write_text(MARKER + "\n", encoding="utf-8")
        turns.run = s
        s.send("Check pending read cancellation\r")
        s.expect(FINAL, timeout=10)
        assert len(s.requests) == 7, (len(s.requests), s.requests)

        started = tool_receipt(s.requests, 1, "spawn-cancel")
        assert started.get("status") == "running", started
        assert started["cell_id"], started
        assert started.get("output", "") == "", started
        assert not started.get("error"), started

        cancelled = tool_receipt(s.requests, 2, "cancel-pending")
        assert cancelled.get("status") == "cancelled", cancelled
        assert cancelled["cell_id"] == started["cell_id"], cancelled

        absent = tool_receipt(s.requests, 3, "check-cancelled")
        assert absent.get("status") == "completed", absent
        assert absent["cell_id"], absent
        assert not absent.get("error"), absent
        assert json.loads(absent.get("output", "null")) is None, absent

        # No request made before the control check can carry the hidden read body.
        assert MARKER not in json.dumps(s.requests[:4], ensure_ascii=False), s.requests[:4]

        queued = tool_receipt(s.requests, 4, "spawn-commit")
        assert queued.get("status") == "running", queued
        assert queued["cell_id"], queued
        assert queued.get("output", "") == "", queued
        assert not queued.get("error"), queued

        waited = tool_receipt(s.requests, 5, "wait-commit")
        assert waited.get("status") == "completed", waited
        assert waited["cell_id"] == queued["cell_id"], waited
        assert waited.get("output", "").strip() == "read-ok", waited
        assert not waited.get("error"), waited

        present = tool_receipt(s.requests, 6, "check-committed")
        assert present.get("status") == "completed", present
        assert present["cell_id"], present
        assert not present.get("error"), present
        values = json.loads(present.get("output", "null"))
        assert isinstance(values, list) and len(values) == 2, values
        assert values[0] is None, values
        assert isinstance(values[1], str) and MARKER in values[1], values

        assert s.quit() == 0, (s.code, s.text[-900:])


if __name__ == "__main__":
    check()
    print("OK: max_wait:0 leaves queued reads pending; cancel discards, positive wait commits")
