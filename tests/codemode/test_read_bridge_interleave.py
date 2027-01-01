#!/usr/bin/env python3
"""Interleave two passive Code Mode cells sharing one chat session.

Run: python3 -B tests/codemode/test_read_bridge_interleave.py ./term-llm

Both cells are spawned with max_wait:0, so each queued read_file request stays
unserviced and the cells remain passive. Waiting for the second cell must
service only that cell's request: cell identities, broker replies and staged
state stay separate. The first cell is then collected or cancelled without any
result from the second cell leaking across cells or into its state. Each cell
reads its own synthetic fixture file with a distinct marker.
"""

import json

from chat_driver import Chat
from cell_fixture import CellTurns, cell_receipt


ALPHA_FILE = "interleave-alpha.txt"
BETA_FILE = "interleave-beta.txt"
ALPHA_MARKER = "INTERLEAVE_ALPHA_FIXTURE_7F2C"
BETA_MARKER = "INTERLEAVE_BETA_FIXTURE_3D9A"
ALPHA_STATE = "INTERLEAVE_ALPHA_STATE_8E1B"
BETA_STATE = "INTERLEAVE_BETA_STATE_5C4D"
ALPHA_PENDING = "INTERLEAVE_ALPHA_PENDING_1A2B"
BETA_PENDING = "INTERLEAVE_BETA_PENDING_4C5D"

ALPHA_STATE_KEY = "interleave_alpha_state"
BETA_STATE_KEY = "interleave_beta_state"
ALPHA_PENDING_KEY = "interleave_alpha_pending"
BETA_PENDING_KEY = "interleave_beta_pending"
ALPHA_OK_KEY = ALPHA_STATE_KEY + "_ok"

COLLECT_PROMPT = "Interleave two passive read cells and collect both"
COLLECT_FINAL = "Interleaved cells collected"
CANCEL_PROMPT = "Interleave two passive read cells and cancel the first"
CANCEL_FINAL = "Interleaved cells cancelled"

TOOL_ARGS = ("--tools", "spawn_script,read_file")


def runtime_string(literal):
    """Split a synthetic marker so echoed JS source never contains it."""
    cut = len(literal) // 2
    return f"'{literal[:cut]}' + '{literal[cut:]}'"


def read_cell(path, pending_key, pending_literal, state_key, state_literal):
    # Stage state before the read so a cancelled pending cell must discard it.
    return (
        f"store('{pending_key}', {runtime_string(pending_literal)});"
        f"store('{state_key}', {runtime_string(state_literal)});"
        f"const r = await tools.read_file({{path: '{path}'}});"
        f"store('{state_key}_ok', !r.isError);"
        "return r.isError ? 'read-error' : r.text.trim();"
    )


ALPHA_CODE = read_cell(ALPHA_FILE, ALPHA_PENDING_KEY, ALPHA_PENDING,
                       ALPHA_STATE_KEY, ALPHA_STATE)
BETA_CODE = read_cell(BETA_FILE, BETA_PENDING_KEY, BETA_PENDING,
                      BETA_STATE_KEY, BETA_STATE)


def state_probe():
    keys = (ALPHA_STATE_KEY, BETA_STATE_KEY, ALPHA_PENDING_KEY,
            BETA_PENDING_KEY, ALPHA_OK_KEY)
    loads = ", ".join(f"load('{key}') ?? null" for key in keys)
    return f"return JSON.stringify([{loads}]);"


PROBE_CODE = state_probe()


def tool_receipt(requests, index, call_id):
    messages = requests[index]["messages"]
    message = messages[-1]
    assert message.get("role") == "tool", (index, messages)
    assert message.get("tool_call_id") == call_id, (index, messages)
    assert isinstance(message.get("content"), str), (index, message)
    return cell_receipt(message["content"])


def state_values(receipt):
    values = json.loads(receipt.get("output", "null"))
    assert isinstance(values, list) and len(values) == 5, (values, receipt)
    return values


def assert_tool_marker(request, call_id, present, absent):
    """One fixture marker may appear only in the receipt that owns it."""
    for message in request["messages"]:
        if message.get("role") != "tool":
            continue
        content = message.get("content", "")
        if message.get("tool_call_id") == call_id:
            assert present in content, (call_id, message)
            for marker in absent:
                assert marker not in content, (call_id, marker, message)
        else:
            assert present not in content, (call_id, message)


def assert_absent(request_slice, markers):
    wire = json.dumps(request_slice, ensure_ascii=False)
    for marker in markers:
        assert marker not in wire, (marker, wire[-900:])


def write_fixtures(root):
    # No trailing newline: read_file numbers the single fixture line as "1: ".
    (root / ALPHA_FILE).write_text(ALPHA_MARKER, encoding="utf-8")
    (root / BETA_FILE).write_text(BETA_MARKER, encoding="utf-8")


def check_collect():
    turns = CellTurns([
        {"calls": [("spawn-alpha", "spawn_script", {
            "code": ALPHA_CODE,
            "max_wait": 0,
        })]},
        {"calls": [("spawn-beta", "spawn_script", {
            "code": BETA_CODE,
            "max_wait": 0,
        })]},
        {"calls": [("wait-beta", "wait_script", {
            "cell_from": "spawn-beta",
            "max_wait": 5,
        })]},
        {"calls": [("probe-before-alpha", "spawn_script", {
            "code": PROBE_CODE,
            "max_wait": 5,
        })]},
        {"calls": [("wait-alpha", "wait_script", {
            "cell_from": "spawn-alpha",
            "max_wait": 5,
        })]},
        {"calls": [("probe-after-alpha", "spawn_script", {
            "code": PROBE_CODE,
            "max_wait": 5,
        })]},
        [COLLECT_FINAL],
    ])
    with Chat(args=TOOL_ARGS, turns=turns, start=.02, gap=0) as s:
        write_fixtures(s.root)
        turns.run = s
        s.send(COLLECT_PROMPT + "\r")
        s.expect(COLLECT_FINAL, timeout=10)
        assert len(s.requests) == 7, (len(s.requests), s.requests)

        # Both spawns are passive observations with distinct identities and no
        # serviced reply yet.
        alpha_start = tool_receipt(s.requests, 1, "spawn-alpha")
        assert alpha_start["status"] == "running", alpha_start
        assert alpha_start["cell_id"], alpha_start
        assert alpha_start["output"] == "", alpha_start
        assert not alpha_start.get("error"), alpha_start

        beta_start = tool_receipt(s.requests, 2, "spawn-beta")
        assert beta_start["status"] == "running", beta_start
        assert beta_start["cell_id"], beta_start
        assert beta_start["output"] == "", beta_start
        assert not beta_start.get("error"), beta_start
        assert alpha_start["cell_id"] != beta_start["cell_id"]

        # Waiting for the second cell services only its queued read: the reply
        # carries the beta fixture and no alpha fixture or state marker.
        beta_wait = tool_receipt(s.requests, 3, "wait-beta")
        assert beta_wait["status"] == "completed", beta_wait
        assert beta_wait["cell_id"] == beta_start["cell_id"], beta_wait
        assert beta_wait["output"].strip() == "1: " + BETA_MARKER, beta_wait
        assert not beta_wait.get("error"), beta_wait
        assert ALPHA_MARKER not in beta_wait["output"], beta_wait
        for leaked in (ALPHA_STATE, BETA_STATE, ALPHA_PENDING, BETA_PENDING):
            assert leaked not in json.dumps(beta_wait), (leaked, beta_wait)

        # Nothing from the passive alpha cell reached the provider, and beta's
        # staged state stayed inside the shared store rather than its receipt.
        assert_absent(s.requests[:4], (ALPHA_MARKER, ALPHA_STATE, ALPHA_PENDING))
        assert_absent(s.requests[:4], (BETA_STATE, BETA_PENDING))

        # Beta committed its own state; alpha's staged writes are still pending
        # because its queued read was not serviced while waiting for beta.
        before = tool_receipt(s.requests, 4, "probe-before-alpha")
        assert before["status"] == "completed", before
        assert before["cell_id"], before
        assert not before.get("error"), before
        assert state_values(before) == [
            None, BETA_STATE, None, BETA_PENDING, None,
        ], before
        assert_absent(s.requests[:5], (ALPHA_MARKER, ALPHA_STATE, ALPHA_PENDING))

        # Collecting the first cell returns its own fixture reply and commits
        # its own staged state without copying the second cell's result.
        alpha_wait = tool_receipt(s.requests, 5, "wait-alpha")
        assert alpha_wait["status"] == "completed", alpha_wait
        assert alpha_wait["cell_id"] == alpha_start["cell_id"], alpha_wait
        assert alpha_wait["output"].strip() == "1: " + ALPHA_MARKER, alpha_wait
        assert not alpha_wait.get("error"), alpha_wait
        assert BETA_MARKER not in alpha_wait["output"], alpha_wait
        for leaked in (ALPHA_STATE, BETA_STATE, ALPHA_PENDING, BETA_PENDING):
            assert leaked not in json.dumps(alpha_wait), (leaked, alpha_wait)

        after = tool_receipt(s.requests, 6, "probe-after-alpha")
        assert after["status"] == "completed", after
        assert after["cell_id"], after
        assert not after.get("error"), after
        assert state_values(after) == [
            ALPHA_STATE, BETA_STATE, ALPHA_PENDING, BETA_PENDING, True,
        ], after

        # Each wait receipt stays paired with its own call id and fixture.
        final = s.requests[-1]
        assert_tool_marker(final, "wait-beta", BETA_MARKER, (ALPHA_MARKER,))
        assert_tool_marker(final, "wait-alpha", ALPHA_MARKER, (BETA_MARKER,))

        assert s.quit() == 0, (s.code, s.text[-900:])


def check_cancel():
    turns = CellTurns([
        {"calls": [("spawn-alpha", "spawn_script", {
            "code": ALPHA_CODE,
            "max_wait": 0,
        })]},
        {"calls": [("spawn-beta", "spawn_script", {
            "code": BETA_CODE,
            "max_wait": 0,
        })]},
        {"calls": [("wait-beta", "wait_script", {
            "cell_from": "spawn-beta",
            "max_wait": 5,
        })]},
        {"calls": [("cancel-alpha", "cancel_script", {"cell_from": "spawn-alpha"})]},
        {"calls": [("probe-state", "spawn_script", {
            "code": PROBE_CODE,
            "max_wait": 5,
        })]},
        [CANCEL_FINAL],
    ])
    with Chat(args=TOOL_ARGS, turns=turns, start=.02, gap=0) as s:
        write_fixtures(s.root)
        turns.run = s
        s.send(CANCEL_PROMPT + "\r")
        s.expect(CANCEL_FINAL, timeout=10)
        assert len(s.requests) == 6, (len(s.requests), s.requests)

        alpha_start = tool_receipt(s.requests, 1, "spawn-alpha")
        assert alpha_start["status"] == "running", alpha_start
        assert alpha_start["cell_id"], alpha_start
        assert alpha_start["output"] == "", alpha_start
        assert not alpha_start.get("error"), alpha_start

        beta_start = tool_receipt(s.requests, 2, "spawn-beta")
        assert beta_start["status"] == "running", beta_start
        assert beta_start["cell_id"], beta_start
        assert beta_start["output"] == "", beta_start
        assert not beta_start.get("error"), beta_start

        beta_wait = tool_receipt(s.requests, 3, "wait-beta")
        assert beta_wait["status"] == "completed", beta_wait
        assert beta_wait["cell_id"] == beta_start["cell_id"], beta_wait
        assert beta_wait["output"].strip() == "1: " + BETA_MARKER, beta_wait
        assert not beta_wait.get("error"), beta_wait
        assert ALPHA_MARKER not in beta_wait["output"], beta_wait
        assert_absent(s.requests[:4], (ALPHA_MARKER, ALPHA_STATE, ALPHA_PENDING))

        # The first cell's read is still queued, so cancel stops a live cell
        # and returns only the cancellation status, never a sibling result.
        cancelled = tool_receipt(s.requests, 4, "cancel-alpha")
        assert cancelled["status"] == "cancelled", cancelled
        assert cancelled["cell_id"] == alpha_start["cell_id"], cancelled
        assert cancelled["output"] == "", cancelled
        assert not cancelled.get("error"), cancelled
        for leaked in (ALPHA_MARKER, BETA_MARKER, ALPHA_STATE, BETA_STATE,
                       ALPHA_PENDING, BETA_PENDING):
            assert leaked not in json.dumps(cancelled), (leaked, cancelled)

        probe = tool_receipt(s.requests, 5, "probe-state")
        assert probe["status"] == "completed", probe
        assert probe["cell_id"], probe
        assert not probe.get("error"), probe
        assert state_values(probe) == [
            None, BETA_STATE, None, BETA_PENDING, None,
        ], probe

        # The cancelled cell never returned its fixture or committed its
        # staged state; the beta fixture stays with the beta wait receipt.
        assert_absent(s.requests, (ALPHA_MARKER, ALPHA_STATE, ALPHA_PENDING))
        assert_tool_marker(s.requests[-1], "wait-beta", BETA_MARKER,
                           (ALPHA_MARKER,))

        assert s.quit() == 0, (s.code, s.text[-900:])


if __name__ == "__main__":
    check_collect()
    check_cancel()
    print("OK: interleaved passive cells keep identities, replies and state "
          "separate across wait, collect and cancel")
