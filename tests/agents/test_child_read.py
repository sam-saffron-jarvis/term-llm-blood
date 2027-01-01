#!/usr/bin/env python3
"""Real PTY, named child and pinned read: python3 -B tests/agents/test_child_read.py ./term-llm."""

import json
import re
import sys

from chat_driver import Chat
from child_fixture import install_profile


PROFILE = "fixture-reader"
SYSTEM = "Wave 05 trusted child system instruction"
MODEL = "wave05-parent-model"
CWD = "approved-fixture-root"
FILE = "evidence.txt"
QUESTION = "Delegate one scoped file read."
PARENT_CALL = "parent-spawn-05"
CHILD_CALL = "child-read-05"
CHILD_REPLY = "Child verified the evidence."
PARENT_REPLY = "Parent received the child result."
SPAWN_ARGS = {
    "agent_name": PROFILE,
    "prompt": "Read the selected evidence lines.",
    "cwd": CWD,
    "wait": 15,
}
READ_ARGS = {"path": FILE, "start_line": 2, "end_line": 3}
FILE_BODY = "skip first line\nscoped blue evidence\nscoped green evidence\nskip last line\n"
NUMBERED = "2: scoped blue evidence\n3: scoped green evidence"


def tool_names(request):
    return [entry["function"]["name"] for entry in request.get("tools", [])]


def replay(initial, followup, call_id, name, args):
    """Only the expected assistant call and its matched tool result are appended."""
    messages = followup["messages"]
    assert messages[:-2] == initial["messages"], messages
    assistant, tool = messages[-2:]
    assert [assistant["role"], tool["role"]] == ["assistant", "tool"], messages
    call, = assistant["tool_calls"]
    assert (call["id"], call["type"], call["function"]["name"]) == (call_id, "function", name), call
    assert json.loads(call["function"]["arguments"]) == args, call
    assert tool["tool_call_id"] == call_id, tool
    return tool["content"]


class PeerTurns(list):
    """The scripted peer releases the child final only after a real read replay."""

    def __init__(self):
        super().__init__([
            {"calls": [(PARENT_CALL, "spawn_agent", SPAWN_ARGS)]},
            {"calls": [(CHILD_CALL, "read_file", READ_ARGS)]},
            [CHILD_REPLY],
            [PARENT_REPLY],
        ])
        self.requests = None
        self.error = None

    def __getitem__(self, index):
        # Chat records each full HTTP request before asking for its reply.
        if index in (1, 2):
            try:
                first = self.requests[1]
                request = self.requests[index]
                assert request["model"] == self.requests[0]["model"] == MODEL, request
                assert tool_names(request) == ["read_file"], request
                if index == 1:
                    messages = first["messages"]
                    assert [m["role"] for m in messages] == ["system", "user"], messages
                    assert messages[0]["content"].strip() == SYSTEM, messages
                    assert messages[1]["content"].strip() == SPAWN_ARGS["prompt"], messages
                else:
                    content = replay(first, request, CHILD_CALL, "read_file", READ_ARGS)
                    assert content == NUMBERED, content
            except (AssertionError, KeyError, TypeError, ValueError) as exc:
                # Report server-side checks on the test thread, not just as a
                # swallowed handler exception or a timeout on the PTY.
                self.error = self.error or (index, exc)
                return ["Synthetic peer rejected the child request."]
        return super().__getitem__(index)


def install_fixture(root):
    install_profile(
        root / ".config", PROFILE,
        "name: Fixture Reader Display Name\n"
        "description: Synthetic named child\n"
        "provider: ollama\n"
        "model: ignored-profile-model\n"
        "max_turns: 3\n"
        "agents_md: false\n"
        "tools:\n"
        "  enabled: [read_file]\n",
        SYSTEM + "\n",
    )
    (root / CWD).mkdir()
    (root / CWD / FILE).write_text(FILE_BODY, encoding="utf-8")
    (root / FILE).write_text("Wrong directory decoy\n" * 3, encoding="utf-8")


def check():
    turns = PeerTurns()
    with Chat(args=("-p", "ollama:initial-fixture", "--tools", "spawn_agent,read_file"),
              turns=turns, cols=150, rows=42) as s:
        turns.requests = s.requests
        install_fixture(s.root)
        s.send(f"/model ollama:{MODEL}\r")
        s.expect(f"Switched model to ollama:{MODEL}")
        s.send(QUESTION + "\r")
        s.expect("Allow spawn_agent?")
        s.expect("y/n")
        approval = s.text.rsplit("Allow spawn_agent?", 1)[-1].split("y/n", 1)[0]
        argument_block, separator, scope = approval.partition("Scope:")
        assert separator and "Arguments:" in argument_block, approval
        displayed = re.findall(r"^\| (.*)$", argument_block, flags=re.MULTILINE)
        assert json.loads("".join(displayed)) == SPAWN_ARGS, approval
        for text in ("at most read_file", "cwd", "no extra roots", "same provider"):
            assert text in scope.lower(), approval
        assert CWD not in scope and SPAWN_ARGS["prompt"] not in scope, approval

        # Synchronize on the complete consent frame. The only quiet window is
        # for the negative assertion; subsequent steps wait for actual output.
        assert len(s.requests) == 1, s.requests
        first = s.requests[0]
        assert first["messages"][-1] == {"role": "user", "content": QUESTION}, first
        assert {"spawn_agent", "read_file"} <= set(tool_names(first)), first
        s.read(.25)
        assert len(s.requests) == 1, ("child contacted the peer before approval", s.requests)
        s.send("y")

        try:
            s.expect(PARENT_REPLY, timeout=20)
        except AssertionError as exc:
            if turns.error is not None:
                raise AssertionError(("synthetic peer rejected child traffic", turns.error)) from exc
            raise
        s.expect_idle(timeout=6)
        assert turns.error is None, turns.error
        assert len(s.requests) == 4, (s.requests, s.text[-1200:])
        receipt = json.loads(replay(first, s.requests[3], PARENT_CALL, "spawn_agent", SPAWN_ARGS))
        assert receipt["status"] == "completed", receipt
        assert receipt["output"].strip() == CHILD_REPLY, receipt
        assert receipt["run_generation"] == 1, receipt
        assert receipt["read_ok"] == 1 and receipt["read_error"] == 0, receipt
        assert receipt["agent_id"], receipt
        parent_wire = json.dumps(s.requests[3])
        assert FILE not in parent_wire and "scoped blue evidence" not in parent_wire, parent_wire

        s.send("\x0f")  # Ctrl+O: open Inspector, initially compact.
        s.expect("Inspector")
        s.send("\x05")  # Ctrl+E: reveal expanded message traces.
        s.expect("Tool Trace")
        s.expect(
            f"spawn_agent | Status: completed | Agent: {receipt['agent_id']} | "
            f"Generation: 1 | Reads: 1 ok, 0 failed | Output: {CHILD_REPLY}"
        )
        trace = s.text.rsplit("Tool Trace", 1)[-1]
        assert FILE not in trace and "scoped blue evidence" not in trace, trace
        assert "Allow read_file?" not in s.text, s.text[-1200:]
        assert len(s.requests) == 4, ("opening Inspector sent HTTP", s.requests)
        s.send("q")
        s.expect_idle()
        assert s.quit() == 0, s.text[-1200:]


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    check()
    print("OK: approved named child reads its scoped fixture, replays the result, and displays Inspector progress")
