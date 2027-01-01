#!/usr/bin/env python3
"""Cancel a chat turn mid-stream: python3 -B tests/session/test_history_chat_cancel.py ./term-llm.

Uses a real PTY and the loopback SSE fixture. The first streamed reply is
cancelled after partial output, a different turn completes, and the session
store is then read only by fresh CLI processes. Only the completed pair may be
saved, and chat must exit with the terminal restored.
"""

import json
import os
from pathlib import Path
import pty
import re
import subprocess
import sys
import tempfile
import termios

from chat_driver import Chat


FIRST_PROMPT = "Cancel this unfinished prompt"
NEXT_PROMPT = "Ask the settled question"
PARTIAL = "Partial cancelled fixture reply"
LATE = "UNEXPECTEDLATECANCELLEDCHUNK"
NEXT_REPLY = "Completed fresh fixture answer"
GAP = 3.0
TIMEOUT = 10
ID_RE = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{16}\b")
DEC_MODE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")


def default_termios():
    # Chat has already painted when it returns, so use an untouched PTY.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


def assert_restored(s, before, label):
    after = termios.tcgetattr(s.fd)
    assert after == before, (label, "termios not restored", before, after)
    modes = [(params.split(b";"), action) for params, action in DEC_MODE.findall(s.raw)]
    for mode, entered, restored in ((b"1049", b"h", b"l"), (b"25", b"l", b"h"),
                                    (b"2004", b"h", b"l")):
        actions = [action for params, action in modes if mode in params]
        # Bracketed paste must be switched back off if chat enabled it.
        if mode == b"2004" and entered not in actions:
            continue
        assert entered in actions and actions[-1] == restored, (label, mode, actions)


def assert_request(request, prompt, label):
    messages = request["messages"]
    assert request.get("stream") is True, (label, request)
    assert messages[-1].get("role") == "user", (label, messages)
    assert messages[-1].get("content") == prompt, (label, messages)
    assert all(LATE not in (message.get("content") or "") for message in messages), (
        label, messages)


def cli_env(root):
    return {
        "PATH": "/usr/bin:/bin",
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / ".config"),
        "LC_ALL": "C.UTF-8",
        "SHELL": "/bin/sh",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }


def run_cli(binary, root, *args):
    proc = subprocess.run(
        [str(binary), *args],
        cwd=str(root),
        env=cli_env(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=TIMEOUT,
    )
    assert proc.returncode == 0, (args, proc.returncode, proc.stderr, proc.stdout)
    assert proc.stderr == b"", (args, proc.stderr)
    return proc.stdout.decode("utf-8")


def read_sessions(binary, root, db, label):
    list_text = run_cli(binary, root, "sessions", "--session-db", str(db), "list")
    assert list_text.endswith("\n"), (label, list_text)
    ids = set(ID_RE.findall(list_text))
    assert len(ids) == 1, (label, "expected exactly one stored session", ids, list_text)
    session_id = ids.pop()
    assert "#1" in list_text, (label, list_text)
    for token in ("chat", "ollama", NEXT_PROMPT):
        assert token in list_text, (label, token, list_text)
    for forbidden in (FIRST_PROMPT, PARTIAL, LATE):
        assert forbidden not in list_text, (label, "cancelled text in list", list_text)

    show_json = run_cli(binary, root, "sessions", "--session-db", str(db),
                        "show", "--json", session_id)
    data = json.loads(show_json)
    session = data["session"]
    assert session["id"] == session_id, (label, session)
    assert session["number"] == 1, (label, session)
    assert session["mode"] == "chat", (label, session)
    assert session["provider"] == "ollama", (label, session)
    assert session["model"] == "fixture", (label, session)
    assert session["user_turns"] == 1, (label, session)
    assert session["status"] == "complete", (label, session)
    assert isinstance(session["created_at"], str) and session["created_at"], session
    assert isinstance(session["updated_at"], str) and session["updated_at"], session

    messages = data["messages"]
    assert len(messages) == 2, (label, messages)
    for sequence, (role, text) in enumerate((("user", NEXT_PROMPT),
                                             ("assistant", NEXT_REPLY))):
        message = messages[sequence]
        assert message["role"] == role, (label, message)
        assert message["sequence"] == sequence, (label, message)
        assert message["turn_index"] == 1, (label, message)
        assert message["text_content"] == text, (label, message)
        assert message["parts"] == [], (label, message)
    for forbidden in (FIRST_PROMPT, PARTIAL, LATE):
        assert forbidden not in show_json, (label, "cancelled text in show JSON", show_json)

    show_text = run_cli(binary, root, "sessions", "--session-db", str(db),
                        "show", session_id)
    assert f"Session: {session_id}" in show_text, (label, show_text)
    lines = show_text.splitlines()
    user_lines = [line for line in lines if line.startswith("user:")]
    assistant_lines = [line for line in lines if line.startswith("assistant:")]
    assert len(user_lines) == 1 and NEXT_PROMPT in user_lines[0], (label, show_text)
    assert len(assistant_lines) == 1 and NEXT_REPLY in assistant_lines[0], (
        label, show_text)
    assert show_text.find(user_lines[0]) < show_text.find(assistant_lines[0]), (
        label, show_text)
    for forbidden in (FIRST_PROMPT, PARTIAL, LATE):
        assert forbidden not in show_text, (label, "cancelled text in show", show_text)

    hit = run_cli(binary, root, "sessions", "--session-db", str(db),
                  "search", NEXT_PROMPT)
    assert session_id in hit and "#1" in hit, (label, hit)
    assert "chat" in hit and "ollama" in hit, (label, hit)
    for forbidden in (FIRST_PROMPT, PARTIAL, LATE):
        assert forbidden not in hit, (label, "cancelled text in search hit", hit)

    for query in (FIRST_PROMPT, PARTIAL):
        missed = run_cli(binary, root, "sessions", "--session-db", str(db),
                         "search", query)
        assert "No results found" in missed, (label, query, missed)
        assert session_id not in missed and "#1" not in missed, (label, query, missed)
        assert NEXT_REPLY not in missed, (label, query, missed)


def run_case(binary, label, key, before):
    with tempfile.TemporaryDirectory(prefix="n01-chat-cancel-") as tmp:
        db = Path(tmp) / "sessions.db"
        sidecars = [Path(f"{db}{suffix}") for suffix in ("-journal", "-wal", "-shm")]
        with Chat(args=("--session-db", str(db)),
                  turns=[[PARTIAL, " " + LATE], [NEXT_REPLY]],
                  gap=GAP) as s:
            assert not db.exists(), (label, "chat opened storage before a completed turn")

            s.send(FIRST_PROMPT + "\r")
            s.expect(PARTIAL)
            assert LATE not in s.text, (label, s.text[-900:])
            assert len(s.requests) == 1, (label, s.requests)
            assert_request(s.requests[0], FIRST_PROMPT, label)

            s.send(key)
            # Wait for the cancelled exchange to settle before the delayed tail,
            # without depending on a wall-clock sleep.
            s.expect("Cancelled", timeout=GAP - 0.5)
            assert len(s.requests) == 1, (label, "cancelled request retried", s.requests)
            for artifact in (db, *sidecars):
                assert not artifact.exists(), (label, "cancelled turn created", artifact)

            s.send(NEXT_PROMPT + "\r")
            s.expect(NEXT_REPLY, timeout=TIMEOUT)
            # The idle footer is painted only after the completed turn returns.
            s.expect_idle(timeout=TIMEOUT)
            assert len(s.requests) == 2, (label, "unexpected provider request", s.requests)
            assert_request(s.requests[1], NEXT_PROMPT, label)
            context = [message.get("content") or "" for message in s.requests[1]["messages"]]
            assert all(FIRST_PROMPT not in text and PARTIAL not in text for text in context), (
                label, "cancelled exchange leaked into next request", context)

            status = s.quit()
            assert status == 0, (label, status, s.text[-900:])
            assert_restored(s, before, label)

            read_sessions(binary, s.root, db, label)
            assert len(s.requests) == 2, (label, "session reads called provider", s.requests)
            assert LATE not in s.text, (label, s.text[-900:])


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    before = default_termios()
    for label, key in (("Esc", b"\x1b"), ("Ctrl-C", b"\x03")):
        run_case(binary, label, key, before)
    print("OK: chat cancellation saves only the completed turn and restores the terminal")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    main()
