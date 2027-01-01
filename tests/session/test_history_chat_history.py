#!/usr/bin/env python3
"""Run with python3 -B tests/session/test_history_chat_history.py ./term-llm."""

import json
from pathlib import Path
import re
import subprocess
import sys

from chat_driver import Chat


BINARY = Path(sys.argv[1]).resolve(strict=True)
DB_NAME = "chat-history.sqlite3"
ID_PATTERN = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{16}\b")
SYSTEM_MARKER = "Use concise harbor descriptions."
TURNS = [
    ("Record the orchard", "Orchard recorded"),
    ("Recall the first landmark", "The orchard came first"),
    ("Record the harbor", "Harbor recorded"),
]


def sessions(root, *args):
    result = subprocess.run(
        [str(BINARY), "--session-db", DB_NAME, "sessions", *args],
        cwd=root,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(root),
            "XDG_CONFIG_HOME": str(root / ".config"),
            "LC_ALL": "C.UTF-8",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        },
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    return result.stdout


def listed_ids(root):
    return ID_PATTERN.findall(sessions(root, "list", "--mode", "chat"))


def show(root, session_id, turns):
    data = json.loads(sessions(root, "show", "--json", session_id))
    meta = data["session"]
    assert meta["id"] == session_id, meta
    assert meta["mode"] == "chat" and meta["status"] == "complete", meta
    assert meta["user_turns"] == len(turns), meta
    expected = []
    for turn_index, (prompt, reply) in enumerate(turns, 1):
        expected.extend([
            (len(expected), turn_index, "user", prompt, []),
            (len(expected) + 1, turn_index, "assistant", reply, []),
        ])
    actual = [
        (m["sequence"], m["turn_index"], m["role"], m["text_content"], m["parts"])
        for m in data["messages"]
    ]
    # The exact pairs exclude local slash commands and the synthetic system instruction.
    assert actual == expected, (actual, expected)
    assert SYSTEM_MARKER not in json.dumps(data), data
    return data


def submit(chat, index):
    prompt, reply = TURNS[index]
    chat.send(prompt + "\r")
    chat.expect(reply)
    # A streamed delta can paint before DONE. Wait for the idle footer before
    # sending another key or opening the store in a separate CLI process.
    chat.expect_idle()


with Chat(args=("--session-db", DB_NAME),
          turns=[[reply] for _, reply in TURNS], gap=0) as chat:
    submit(chat, 0)
    first_id, = listed_ids(chat.root)
    show(chat.root, first_id, TURNS[:1])

    chat.send(f"/system {SYSTEM_MARKER}\r")
    # Pinned Go cmdSystem uses this notice and preserves the full short prompt.
    chat.expect(f"System prompt set for this session: {SYSTEM_MARKER}")
    submit(chat, 1)
    assert listed_ids(chat.root) == [first_id]
    before_reset = show(chat.root, first_id, TURNS[:2])
    hit = sessions(chat.root, "search", "Orchard")
    assert ID_PATTERN.findall(hit) == [first_id], hit
    assert TURNS[1][1] in hit and TURNS[0][1] not in hit, hit
    assert chat.requests[1]["messages"][0] == {"role": "system", "content": SYSTEM_MARKER}

    chat.send("/new\r")
    chat.expect("No messages yet.")
    chat.expect_idle()
    assert listed_ids(chat.root) == [first_id]
    submit(chat, 2)
    assert chat.quit() == 0, chat.text
    assert len(chat.requests) == len(TURNS), chat.requests

    ids = listed_ids(chat.root)
    assert len(ids) == 2 and first_id in ids, ids
    new_id, = [session_id for session_id in ids if session_id != first_id]
    assert ids == [new_id, first_id], ids
    assert show(chat.root, first_id, TURNS[:2]) == before_reset
    show(chat.root, new_id, TURNS[2:])

print("OK: PTY chat history shares an ID across turns and preserves it across /new")
