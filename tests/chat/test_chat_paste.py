#!/usr/bin/env python3
"""Check bracketed paste handling in the Blood chat TUI.

Usage:
    python3 -B tests/chat/test_chat_paste.py /path/to/blood-term

Only Python's standard library and the shared chat_driver.Chat fixture are
used.  No test contacts the network or real user configuration.
"""

from __future__ import annotations

import os
import sys
import time

from chat_driver import Chat


PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"


def bracket_paste(payload: str | bytes) -> bytes:
    data = payload.encode("utf-8") if isinstance(payload, str) else payload
    return PASTE_START + data + PASTE_END


def assert_alive(s: Chat) -> None:
    try:
        os.kill(s.pid, 0)
    except ProcessLookupError as exc:
        raise AssertionError(f"chat exited unexpectedly; screen:\n{s.text}") from exc


def wait_requests(s: Chat, count: int, timeout: float = 5.0) -> None:
    """Wait for the scripted provider to receive `count` requests."""
    deadline = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < deadline:
        s.read(0.05)
    assert len(s.requests) == count, (len(s.requests), count, s.text)


def message_text(message: dict) -> str:
    content = message.get("content", "")
    if isinstance(content, list):
        return "".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict)
        )
    return str(content)


def user_messages(request: dict) -> list[str]:
    messages = request.get("messages")
    if messages is None and isinstance(request.get("prompt"), str):
        return [request["prompt"]]
    return [
        message_text(message)
        for message in (messages or [])
        if isinstance(message, dict) and message.get("role") == "user"
    ]


def asserted_user_text(s: Chat, index: int = 0) -> str:
    assert len(s.requests) > index, (len(s.requests), index, s.text)
    users = user_messages(s.requests[index])
    assert users, s.requests[index]
    return users[-1]


def close_clean(s: Chat) -> None:
    # Let the scripted turn finish before asking the TUI to quit.
    s.read(0.3)
    code = s.quit()
    if code is not None:
        assert code == 0, (code, s.text)


def test_paste_embedded_enter_does_not_submit() -> None:
    turns = [["REPLY_PASTE_ENTER_OK"]]
    with Chat(args=(), turns=turns, start=.08, gap=.06, cols=80, rows=24) as s:
        assert_alive(s)
        payload = "paste-line-alpha\npaste-line-beta\rpaste-line-gamma\r\npaste-line-omega"
        s.send(bracket_paste(payload))
        s.read(0.4)
        assert_alive(s)
        assert len(s.requests) == 0, (
            "embedded Enter in a bracketed paste submitted a request",
            s.requests,
        )

        # Only an explicit Enter submits the whole pasted draft at once.
        s.send(b"\r")
        wait_requests(s, 1)
        s.expect("REPLY_PASTE_ENTER_OK", timeout=5)
        assert len(s.requests) == 1, len(s.requests)

        text = asserted_user_text(s)
        markers = [
            "paste-line-alpha",
            "paste-line-beta",
            "paste-line-gamma",
            "paste-line-omega",
        ]
        positions = [text.find(marker) for marker in markers]
        assert all(pos >= 0 for pos in positions), (text, positions)
        assert positions == sorted(positions), (text, positions)
        close_clean(s)


def test_paste_control_text_is_sanitized() -> None:
    turns = [["REPLY_PASTE_CONTROL_OK"]]
    with Chat(args=(), turns=turns, start=.08, gap=.06, cols=80, rows=24) as s:
        assert_alive(s)
        # Raw terminal controls embedded in a paste must not act on the
        # terminal, the TUI, or the composer.  Keep this under 100 columns so
        # it is not collapsed into a paste placeholder.
        payload = (
            "CTRL_A "
            "\x1b[31mRED_MARK\x1b[0m "
            "\x1b]0;TITLE_INJECT\x07 "
            "\x1b[2J\x1b[H "
            "\x03ETX_MARK "
            "\x04EOT_MARK "
            "\\x1b[2JLITERAL_ESC "
            "CTRL_Z"
        )
        s.send(bracket_paste(payload))
        s.read(0.4)
        assert_alive(s)
        assert len(s.requests) == 0, (
            "control characters in a paste submitted a request",
            s.requests,
        )
        # The OSC title sequence must be rendered as inert text, never
        # written to the terminal as a live control sequence.
        assert b"\x1b]0;TITLE_INJECT" not in s.raw, s.raw[-2000:]

        s.send(b"\r")
        wait_requests(s, 1)
        s.expect("REPLY_PASTE_CONTROL_OK", timeout=5)

        text = asserted_user_text(s)
        for marker in (
            "CTRL_A",
            "RED_MARK",
            "ETX_MARK",
            "EOT_MARK",
            "CTRL_Z",
        ):
            assert marker in text, (marker, text)
        # Literal backslash escapes stay ordinary text.
        assert "\\x1b[2JLITERAL_ESC" in text, text
        # Live control bytes must not survive into the submitted message.
        for control in ("\x1b", "\x07", "\x03", "\x04"):
            assert control not in text, (repr(control), text)
        close_clean(s)


def test_pasted_slash_text_is_not_a_command() -> None:
    turns = [["REPLY_PASTE_SLASH_OK"]]
    with Chat(args=(), turns=turns, start=.08, gap=.06, cols=80, rows=24) as s:
        assert_alive(s)
        # A lone pasted slash command must not run immediately on paste.
        s.send(bracket_paste("/quit"))
        s.read(0.4)
        assert_alive(s)
        assert len(s.requests) == 0, s.requests

        # Remove the pasted draft, then add a safe plain prefix before the
        # next paste so submission is ordinary text rather than a command.
        s.send(b"\x7f" * 5)
        s.send(b"\x15")
        s.read(0.15)
        s.send("safe prefix ")

        payload = "/quit\n/help\nPASTE_SLASH_MARKER"
        s.send(bracket_paste(payload))
        s.read(0.4)
        assert_alive(s)
        assert len(s.requests) == 0, (
            "embedded Enter after slash text submitted a request",
            s.requests,
        )

        s.send(b"\r")
        wait_requests(s, 1)
        s.expect("REPLY_PASTE_SLASH_OK", timeout=5)
        assert len(s.requests) == 1, len(s.requests)

        text = asserted_user_text(s)
        assert text.startswith("safe prefix "), text
        for marker in ("/quit", "/help", "PASTE_SLASH_MARKER"):
            assert marker in text, (marker, text)
        close_clean(s)


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(
            "usage: python3 -B tests/chat/test_chat_paste.py /path/to/blood-term"
        )
    test_paste_embedded_enter_does_not_submit()
    test_paste_control_text_is_sanitized()
    test_pasted_slash_text_is_not_a_command()
    print("OK: bracketed paste keeps Enter/control text inert and does not run slash commands")


if __name__ == "__main__":
    main()
