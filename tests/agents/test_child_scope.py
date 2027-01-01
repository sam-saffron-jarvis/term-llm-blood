#!/usr/bin/env python3
"""Native child path/tool boundaries: python3 -B tests/agents/test_child_scope.py ./term-llm."""

import json
import os

from chat_driver import Chat
from child_fixture import tool_result
from test_child_read import CWD, FILE, MODEL, SPAWN_ARGS, install_fixture, tool_names

FINAL = "Parent received the scoped result."
CHILD = "Scope controls checked."
CANARY = "SYNTHETIC-DENIED-CONTENT"
ARGS = ("-p", f"ollama:{MODEL}", "--tools", "spawn_agent,read_file")


def check_reads():
    paths = ("../outside.txt", ".hidden", "symlink.txt", "hardlink.txt", "fifo", "token.txt", "next-token.txt")
    calls = [(f"denied-{i}", "read_file", {"path": path}) for i, path in enumerate(paths)]
    calls += [
        ("allowed", "read_file", {"path": FILE, "start_line": 2, "end_line": 2}),
        ("unselected-write", "write_file", {"path": FILE, "content": CANARY}),
        ("unselected-spawn", "spawn_agent", SPAWN_ARGS),
    ]
    class Peer(list):
        def __getitem__(self, index):
            if index == 1:
                # The child already opened its tool host before its first HTTP
                # request. Update the synthetic alias before it receives calls.
                scope = self.scope
                (scope / "replacement-link.txt").symlink_to("next-token.txt")
                (scope / "replacement-link.txt").replace(scope / "token-link.txt")
            return super().__getitem__(index)

    turns = Peer([
        {"calls": [("parent-spawn", "spawn_agent", SPAWN_ARGS)]},
        {"calls": calls},
        [CHILD],
        [FINAL],
    ])
    # Use a synthetic file URI via an alias whose target resolves in the child.
    # The Ollama peer never needs the proxy token to serve its requests.
    suffix = 'proxy:\n  token: "file:///proc/self/cwd/token-link.txt"\n'
    with Chat(args=ARGS, turns=turns, cols=150, rows=36, config_suffix=suffix,
              start=.01, gap=.01) as chat:
        install_fixture(chat.root)
        scope = chat.root / CWD
        turns.scope = scope
        body = (scope / FILE).read_bytes()
        outside = chat.root / "outside.txt"
        outside.write_text(CANARY, encoding="utf-8")
        (scope / ".hidden").write_text(CANARY, encoding="utf-8")
        (scope / "symlink.txt").symlink_to(outside)
        (scope / "token.txt").write_text(CANARY, encoding="utf-8")
        (scope / "next-token.txt").write_text(CANARY, encoding="utf-8")
        (scope / "token-link.txt").symlink_to("token.txt")
        os.link(outside, scope / "hardlink.txt")
        os.mkfifo(scope / "fifo")
        chat.send("Check the approved scope.\r")
        chat.expect("Scope:")
        chat.expect("y/n")
        chat.send("y")
        chat.expect(FINAL, timeout=20)
        chat.expect_idle()
        assert len(chat.requests) == 4, chat.requests
        _, child, child_replay, parent_replay = chat.requests
        assert tool_names(child) == tool_names(child_replay) == ["read_file"]
        assert tool_result(child_replay, "allowed") == "2: scoped blue evidence"
        reasons = ("outside or protected", "outside or protected", "unsafe", "unsafe", "unsafe",
                   "path is protected", "path is protected")
        for i, (path, reason) in enumerate(zip(paths, reasons)):
            denied = tool_result(child_replay, f"denied-{i}")
            assert reason in denied.lower() and CANARY not in denied and path not in denied, denied
        # Calls invented by the provider are rejected before tool dispatch.
        for call_id, name in (("unselected-write", "write_file"), ("unselected-spawn", "spawn_agent")):
            error = tool_result(child_replay, call_id)
            assert error == f"Error: tool not registered: {name}", error
        assert (scope / FILE).read_bytes() == body
        row = json.loads(tool_result(parent_replay, "parent-spawn"))
        assert row["status"] == "completed" and row["output"].strip() == CHILD, row
        assert (row["read_ok"], row["read_error"]) == (1, len(paths)), row
        assert chat.quit() == 0


def check_replaced_scope():
    turns = [
        {"calls": [("replace-spawn", "spawn_agent", SPAWN_ARGS)]},
        {"calls": [("replace-list", "list_agents", {})]},
        [FINAL],
    ]
    with Chat(args=ARGS, turns=turns, cols=150, rows=36) as chat:
        install_fixture(chat.root)
        chat.send("Check the original scoped directory.\r")
        chat.expect("Scope:")
        chat.expect("y/n")
        assert len(chat.requests) == 1, chat.requests
        scope = chat.root / CWD
        scope.rename(chat.root / "previous-scope")
        scope.mkdir()
        (scope / FILE).write_text(CANARY, encoding="utf-8")
        chat.send("y")
        chat.expect(FINAL)
        chat.expect_idle()
        assert len(chat.requests) == 3, chat.requests
        error = tool_result(chat.requests[1], "replace-spawn")
        assert "scope changed" in error.lower(), error
        assert json.loads(tool_result(chat.requests[2], "replace-list")) == []
        assert CANARY not in json.dumps(chat.requests)
        assert chat.quit() == 0


if __name__ == "__main__":
    check_reads()
    check_replaced_scope()
    print("OK: native child refuses disallowed paths/tools and never launches into a replaced scope")
