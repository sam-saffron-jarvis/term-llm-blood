#!/usr/bin/env python3
"""Continue a scoped child; denial and malformed startup preserve its receipt.

Run: python3 -B tests/test_n05_child_continue.py ./term-llm
"""

import json
import re
import sys

from chat_driver import Chat
from n05_child_fixture import install_profile


PROFILE = "continue-reader"
SYSTEM = "Wave 05 continuation child system instruction"
MODEL = "wave05-continue-model"
CWD = "continue-scope"
NOTE = "scoped.txt"
CHILD_PROMPT = "Read the scoped note for the first generation."
CONTINUE_1 = "Read the same scoped note again and finish."
CONTINUE_2 = "This denied continuation must never launch."
CONTINUE_3 = "This approved continuation has a malformed profile."
QUESTION = "Delegate one scoped read, then continue it once."
WAIT = 20

SPAWN_CALL = "spawn-continue-05"
READ_CALL_1 = "child-read-continue-05a"
READ_CALL_2 = "child-read-continue-05b"
CONTINUE_CALL_1 = "continue-call-05a"
CONTINUE_CALL_2 = "continue-call-05b"
CONTINUE_CALL_3 = "continue-call-05c"
LIST_CALL = "list-continue-05"
WAIT_CALL = "wait-continue-05"
WAIT_STEPS = (
    ("collect", "any", True),
    ("collect", "any", False),
    ("collect", "all", True),
)

SPAWN_ARGS = {
    "agent_name": PROFILE,
    "prompt": CHILD_PROMPT,
    "cwd": CWD,
    "wait": WAIT,
}
READ_ARGS = {"path": NOTE, "start_line": 1, "end_line": 1}
LIST_ARGS = {}

CHILD_NOTE_BODY = "continued child scope evidence\n"
CHILD_NUMBERED = "1: continued child scope evidence"
PARENT_DECOY_BODY = "parent decoy must not be read\n"

GEN1_PREFIX = "GEN1-BOUNDED-START:"
GEN1_TAIL = ":GEN1-UNBOUNDED-TAIL"
GEN1_OUTPUT = GEN1_PREFIX + "x" * 12000 + GEN1_TAIL
GEN2_OUTPUT = "GEN2_FINAL: same scoped read complete"
FINAL = "Parent handled denied second continue"


def tool_names(request):
    return [entry["function"]["name"] for entry in request.get("tools", [])]


def replay(initial, followup, call_id, name, args):
    """Only the expected assistant call and its matched tool result are appended."""
    messages = followup["messages"]
    assert messages[:-2] == initial["messages"], messages
    assistant, tool = messages[-2:]
    assert [assistant["role"], tool["role"]] == ["assistant", "tool"], messages
    call, = assistant["tool_calls"]
    assert (call["id"], call["type"], call["function"]["name"]) == (
        call_id, "function", name
    ), call
    assert json.loads(call["function"]["arguments"]) == args, call
    assert tool["tool_call_id"] == call_id, tool
    return tool["content"]


def approval_scope(chat, name, expected_args, forbidden):
    chat.expect(f"Allow {name}?", timeout=20)
    chat.expect("y/n", timeout=8)
    approval = chat.text.rsplit(f"Allow {name}?", 1)[-1].split("y/n", 1)[0]
    argument_block, separator, scope = approval.partition("Scope:")
    assert separator and "Arguments:" in argument_block, approval
    displayed = re.findall(r"^\| (.*)$", argument_block, flags=re.MULTILINE)
    assert json.loads("".join(displayed)) == expected_args(), approval
    for text in ("at most read_file", "cwd", "no extra roots", "same provider"):
        assert text in scope.lower(), approval
    for raw in forbidden:
        assert raw not in scope, approval
    return scope


def assert_parent(request):
    offered = set(tool_names(request))
    assert {"spawn_agent", "read_file", "continue_agent", "list_agents"} <= offered, offered


class PeerTurns(list):
    """Server responses that follow the emitted child ID across generations."""

    def __init__(self):
        super().__init__([
            {"calls": [(SPAWN_CALL, "spawn_agent", SPAWN_ARGS)]},
            {"calls": [(READ_CALL_1, "read_file", READ_ARGS)]},
            [GEN1_OUTPUT],
            [],
            {"calls": [(READ_CALL_2, "read_file", READ_ARGS)]},
            [GEN2_OUTPUT],
            [],
            [],  # denied continue replay -> malformed continue
            [],  # failed startup replay -> list
            *([] for _ in WAIT_STEPS),
            [FINAL],
        ])
        self.requests = None
        self.error = None
        self.child_indices = []
        self.agent_id = None
        self.run_id_1 = None
        self.continue_args_1 = None
        self.continue_args_2 = None
        self.continue_args_3 = None
        self.gen2_receipt = None

    def wait_case(self, i):
        mode, when, _ = WAIT_STEPS[i]
        return (f"{WAIT_CALL}-{i}", "wait_agent", {
            "agent_ids": [self.agent_id], "mode": mode, "return_when": when, "max_wait": 0,
        })

    def __getitem__(self, index):
        try:
            request = self.requests[index]
            assert request["model"] == MODEL, request
            if index == 0:
                assert_parent(request)
                assert request["messages"][-1] == {
                    "role": "user", "content": QUESTION
                }, request
            elif index == 1:
                names = tool_names(request)
                assert names == ["read_file"], names
                self.child_indices.append(index)
                messages = request["messages"]
                assert [m["role"] for m in messages] == ["system", "user"], messages
                assert messages[0]["content"].strip() == SYSTEM, messages
                assert messages[1]["content"].strip() == CHILD_PROMPT, messages
            elif index == 2:
                names = tool_names(request)
                assert names == ["read_file"], names
                self.child_indices.append(index)
                content = replay(
                    self.requests[1], request, READ_CALL_1, "read_file", READ_ARGS
                )
                assert content == CHILD_NUMBERED, content
            elif index == 3:
                assert_parent(request)
                content = replay(
                    self.requests[0], request, SPAWN_CALL, "spawn_agent", SPAWN_ARGS
                )
                receipt = json.loads(content)
                assert receipt["status"] == "completed", receipt
                assert receipt["agent_id"], receipt
                assert receipt["run_id"], receipt
                assert receipt["run_generation"] == 1, receipt
                assert receipt["read_ok"] == 1 and receipt["read_error"] == 0, receipt
                assert receipt["truncated"] is True, receipt
                assert receipt["output"].startswith(GEN1_PREFIX), receipt["output"][:120]
                assert GEN1_TAIL not in receipt["output"], "output exceeded its bound"
                assert 8000 <= len(receipt["output"]) <= 8192, len(receipt["output"])
                self.agent_id = receipt["agent_id"]
                self.run_id_1 = receipt["run_id"]
                self.continue_args_1 = {
                    "agent_id": self.agent_id,
                    "instructions": CONTINUE_1,
                    "wait": WAIT,
                }
                return {
                    "calls": [(CONTINUE_CALL_1, "continue_agent", self.continue_args_1)]
                }
            elif index == 4:
                names = tool_names(request)
                assert names == ["read_file"], names
                self.child_indices.append(index)
                messages = request["messages"]
                assert [m["role"] for m in messages] == ["system", "user"], messages
                assert messages[0]["content"].strip() == SYSTEM, messages
                prompt = messages[1]["content"]
                for required in (
                    "Previous assignment:", CHILD_PROMPT,
                    "Previous child output:", GEN1_PREFIX,
                    "New instructions:", CONTINUE_1,
                ):
                    assert required in prompt, (required, prompt[:500], prompt[-500:])
                assert GEN1_TAIL not in prompt, "prior output summary was not bounded"
                assert len(prompt) < 10000, len(prompt)
                assert CHILD_NOTE_BODY.strip() not in prompt, "raw prior read leaked"
            elif index == 5:
                names = tool_names(request)
                assert names == ["read_file"], names
                self.child_indices.append(index)
                content = replay(
                    self.requests[4], request, READ_CALL_2, "read_file", READ_ARGS
                )
                assert content == CHILD_NUMBERED, content
            elif index == 6:
                assert_parent(request)
                content = replay(
                    self.requests[3], request, CONTINUE_CALL_1,
                    "continue_agent", self.continue_args_1,
                )
                receipt = json.loads(content)
                assert receipt["status"] == "completed", receipt
                assert receipt["agent_id"] == self.agent_id, receipt
                assert receipt["run_id"], receipt
                assert receipt["run_id"] != self.run_id_1, receipt
                assert receipt["run_generation"] == 2, receipt
                assert receipt["read_ok"] == 1 and receipt["read_error"] == 0, receipt
                assert receipt["output"].strip() == GEN2_OUTPUT, receipt["output"]
                assert receipt.get("truncated") is False, receipt
                self.gen2_receipt = receipt
                self.continue_args_2 = {
                    "agent_id": self.agent_id,
                    "instructions": CONTINUE_2,
                    "wait": WAIT,
                }
                return {
                    "calls": [(CONTINUE_CALL_2, "continue_agent", self.continue_args_2)]
                }
            elif index == 7:
                assert_parent(request)
                content = replay(
                    self.requests[6], request, CONTINUE_CALL_2,
                    "continue_agent", self.continue_args_2,
                )
                assert "denied by user" in content.lower(), content
                assert "run_generation" not in content, content
                self.continue_args_3 = {
                    "agent_id": self.agent_id,
                    "instructions": CONTINUE_3,
                    "wait": WAIT,
                }
                return {"calls": [(CONTINUE_CALL_3, "continue_agent", self.continue_args_3)]}
            elif index == 8:
                assert_parent(request)
                content = replay(self.requests[7], request, CONTINUE_CALL_3,
                                 "continue_agent", self.continue_args_3)
                assert content == "Tool error: local child startup validation failed", content
                return {"calls": [(LIST_CALL, "list_agents", LIST_ARGS)]}
            elif index == 9:
                assert_parent(request)
                content = replay(
                    self.requests[8], request, LIST_CALL, "list_agents", LIST_ARGS
                )
                rows = json.loads(content)
                assert isinstance(rows, list) and len(rows) == 1, rows
                row = rows[0]
                assert row["agent_id"] == self.agent_id, row
                assert row["run_id"] == self.gen2_receipt["run_id"], row
                assert row["run_id"] != self.run_id_1, row
                assert row["run_generation"] == 2, row
                assert row["status"] == "completed", row
                assert row["read_ok"] == 1 and row["read_error"] == 0, row
                assert row.get("output", "") == "", row
                assert not row.get("error"), row
                return {"calls": [self.wait_case(0)]}
            elif index > 9:
                assert_parent(request)
                i = index - 10
                content = replay(self.requests[index - 1], request, *self.wait_case(i))
                row, = json.loads(content)
                assert (row["agent_id"], row["run_id"], row["run_generation"]) == (
                    self.agent_id, self.gen2_receipt["run_id"], 2
                ), row
                assert row["status"] == "completed", row
                assert (row["read_ok"], row["read_error"]) == (1, 0), row
                assert row["output"].strip() == (GEN2_OUTPUT if WAIT_STEPS[i][2] else ""), row
                if i + 1 < len(WAIT_STEPS):
                    return {"calls": [self.wait_case(i + 1)]}
            return super().__getitem__(index)
        except (AssertionError, KeyError, TypeError, ValueError, IndexError) as exc:
            # Surface server-side checks on the test thread rather than losing
            # them as a dropped loopback response or PTY timeout.
            self.error = self.error or (index, exc)
            return ["Synthetic peer rejected the request."]


def install_fixture(root):
    profile = install_profile(
        root / ".config", PROFILE,
        "name: Continue Reader Display Name\n"
        "description: Synthetic continuation child\n"
        "max_turns: 3\n"
        "agents_md: false\n"
        "tools:\n"
        "  enabled: [read_file]\n",
        SYSTEM + "\n",
    )
    scope = root / CWD
    scope.mkdir()
    (scope / NOTE).write_text(CHILD_NOTE_BODY, encoding="utf-8")
    (root / NOTE).write_text(PARENT_DECOY_BODY, encoding="utf-8")
    return profile / "agent.yaml"


def check():
    turns = PeerTurns()
    with Chat(args=("-p", f"ollama:{MODEL}", "--tools", "spawn_agent,read_file"),
              turns=turns, cols=160, rows=44) as s:
        turns.requests = s.requests
        manifest = install_fixture(s.root)
        s.send(QUESTION + "\r")

        approval_scope(s, "spawn_agent", lambda: SPAWN_ARGS, (CWD, CHILD_PROMPT))
        assert len(s.requests) == 1, s.requests
        s.read(.25)
        assert len(s.requests) == 1, ("child contacted the peer before approval", s.requests)
        s.send("y")

        try:
            approval_scope(s, "continue_agent", lambda: turns.continue_args_1, (CWD, CONTINUE_1))
        except AssertionError as exc:
            if turns.error is not None:
                raise AssertionError(("synthetic peer rejected continuation traffic", turns.error)) from exc
            raise
        assert len(s.requests) == 4, (s.requests, s.text[-1200:])
        s.send("y")
        try:
            approval_scope(s, "continue_agent", lambda: turns.continue_args_2, (CWD, CONTINUE_2))
        except AssertionError as exc:
            if turns.error is not None:
                raise AssertionError(("synthetic peer rejected continuation traffic", turns.error)) from exc
            raise
        assert len(s.requests) == 7, (s.requests, s.text[-1200:])
        assert turns.child_indices == [1, 2, 4, 5], turns.child_indices
        s.read(.25)
        assert len(s.requests) == 7, ("child contacted the peer before denial", s.requests)
        assert turns.child_indices == [1, 2, 4, 5], turns.child_indices
        s.send("n")
        try:
            approval_scope(s, "continue_agent", lambda: turns.continue_args_3, (CWD, CONTINUE_3))
        except AssertionError as exc:
            if turns.error is not None:
                raise AssertionError(("synthetic peer rejected continuation traffic", turns.error)) from exc
            raise
        assert len(s.requests) == 8, s.requests
        # Invalidate the profile once the tool is waiting for actual approval.
        # Collection below must still see generation 2 as uncollected.
        manifest.write_text("name: invalid\nname: duplicate\n", encoding="utf-8")
        s.send("y")

        s.expect(FINAL, timeout=15)
        s.expect_idle(timeout=6)
        assert turns.error is None, turns.error
        assert len(s.requests) == 10 + len(WAIT_STEPS), (s.requests, s.text[-1200:])
        assert turns.child_indices == [1, 2, 4, 5], turns.child_indices
        assert all(request["model"] == MODEL for request in s.requests)
        assert s.quit() == 0, s.text[-1200:]
        assert len(s.requests) == 10 + len(WAIT_STEPS), ("request after quit", s.requests)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    check()
    print("OK: scoped continuation, denial, and malformed startup preserve the prior run ID, counters, and collectable output")
