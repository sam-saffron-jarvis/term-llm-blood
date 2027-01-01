#!/usr/bin/env python3
"""Run with python3 -B tests/mcp/test_mcp_panel.py ./term-llm.

Checks that Ctrl+T and /mcp open the MCP panel with the selected server and
its ready state, that Escape closes it without sending anything, and that
opening, searching, and closing the panel never clobbers the chat draft.
"""

import json
import tempfile
import time
from pathlib import Path

from chat_driver import Chat


FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
SECRET = "panel-secret-do-not-display"


def panel_config(log_path):
    return json.dumps({
        "mcpServers": {
            "demo": {
                "command": "python3",
                "args": [str(FIXTURE), str(log_path)],
                "env": {"MCP_TEST_SECRET": SECRET},
            }
        }
    })


def expect_all(s, mark, needles, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        segment = s.text[mark:]
        if all(needle in segment for needle in needles):
            return segment
        if time.monotonic() >= deadline:
            raise AssertionError((needles, segment[-900:]))
        s.read(.025)


def methods(log_path):
    found = []
    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                found.append(json.loads(line).get("method"))
    return found


answers = [
    "Draft reply",
    "Esc reply",
    "Search reply",
    "Slash reply",
    "After reply",
]

with tempfile.TemporaryDirectory(prefix="mcp-panel-") as tmp:
    log_path = Path(tmp) / "fixture.jsonl"
    args = ("--mcp", "demo", "--mcp-config", panel_config(log_path))
    with Chat(args=args, turns=[[answer] for answer in answers], gap=0) as s:
        # Pinned Go dialog.go shows server state/count in the picker;
        # commands_mcp.go reserves actual tool names for /mcp status tools.
        names = ("MCP", "demo", "ready", "3 tools")

        # Ctrl+T opens the picker with server status; Escape closes it and
        # the typed draft is still submitted verbatim.
        s.send("draft one")
        s.read(.15)
        mark = len(s.text)
        s.send(b"\x14")
        expect_all(s, mark, names)
        assert len(s.requests) == 0, s.requests
        s.send(b"\x1b")
        s.read(.25)
        assert len(s.requests) == 0, s.requests
        s.send("\r")
        s.expect(answers[0])
        assert len(s.requests) == 1, s.requests
        assert s.requests[0]["messages"][-1] == {
            "role": "user", "content": "draft one"
        }, s.requests[0]["messages"]
        s.read(.15)

        # Esc closes the panel without clearing the draft; typing continues
        # at the end of the preserved text.
        s.send("esc draft")
        s.read(.15)
        mark = len(s.text)
        s.send(b"\x14")
        expect_all(s, mark, names)
        s.send(b"\x1b")
        s.read(.25)
        assert len(s.requests) == 1, s.requests
        s.send(" tail\r")
        s.expect(answers[1])
        assert len(s.requests) == 2, s.requests
        assert s.requests[1]["messages"][-1] == {
            "role": "user", "content": "esc draft tail"
        }, s.requests[1]["messages"]
        s.read(.15)

        # The panel's own search query is not the draft: searching inside the
        # panel and closing it leaves the draft untouched.
        s.send("search draft")
        s.read(.15)
        mark = len(s.text)
        s.send(b"\x14")
        expect_all(s, mark, names)
        # handlers_dialog.go routes printable keys (including q) to the filter.
        s.send("q")
        expect_all(s, mark, ("No matching servers",))
        s.send(b"\x1b")
        s.read(.25)
        assert len(s.requests) == 2, s.requests
        s.send("\r")
        s.expect(answers[2])
        assert len(s.requests) == 3, s.requests
        assert s.requests[2]["messages"][-1] == {
            "role": "user", "content": "search draft"
        }, s.requests[2]["messages"]
        s.read(.15)

        # /mcp opens the same picker, is never sent to the model, and Escape closes.
        mark = len(s.text)
        s.send("/mcp\r")
        expect_all(s, mark, names)
        assert len(s.requests) == 3, s.requests
        s.send(b"\x1b")
        s.read(.25)
        assert len(s.requests) == 3, s.requests
        s.send("after slash\r")
        s.expect(answers[3])
        assert len(s.requests) == 4, s.requests
        assert s.requests[3]["messages"][-1] == {
            "role": "user", "content": "after slash"
        }, s.requests[3]["messages"]
        s.read(.15)

        # Esc also closes the /mcp panel and leaves the composer clean.
        mark = len(s.text)
        s.send("/mcp\r")
        expect_all(s, mark, names)
        assert len(s.requests) == 4, s.requests
        s.send(b"\x1b")
        s.read(.25)
        assert len(s.requests) == 4, s.requests
        s.send("still fine\r")
        s.expect(answers[4])
        assert len(s.requests) == 5, s.requests
        assert s.requests[4]["messages"][-1] == {
            "role": "user", "content": "still fine"
        }, s.requests[4]["messages"]

        mark = len(s.text)
        s.send("/mcp status tools\r")
        expect_all(s, mark, ("MCP Status", "demo__add", "demo__echo", "demo__fail"))
        s.send(b"\x1b")
        s.read(.25)
        assert SECRET not in s.text, s.text[-900:]
        assert s.quit() == 0, s.text
        assert len(s.requests) == 5, s.requests

    seen = methods(log_path)
    assert "tools/list" in seen, seen
    assert "tools/call" not in seen, seen

print("OK: MCP picker opens via Ctrl+T and /mcp, filters independently, and keeps drafts")
