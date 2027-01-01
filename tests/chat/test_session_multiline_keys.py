#!/usr/bin/env python3
"""Raw PTY input decoding: Alt+Enter, CSI modified Enter, and bracketed paste.

Usage:
    python3 -B tests/chat/test_session_multiline_keys.py ./term-llm

Each mechanism is typed into a real raw-mode PTY.  Nothing may reach the
loopback provider until an explicit carriage-return Enter is sent, and each
separate request must carry the exact UTF-8 prompt bytes produced by that
decoder path.  A pasted fixture also embeds terminal control sequences and
shell-like text to prove they are sanitized or kept inert.

Only Python's standard library and the shared chat_driver.Chat fixture are
used.  No real configuration, network, model, tool, or local command runs.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time

from chat_driver import Chat


ENTER = b"\r"
ALT_ENTER = b"\x1b\r"
CSI_SHIFT_ENTER = b"\x1b[13;2u"
PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"

RAW_EVENT_MARKERS = (
    "N08_OSC_TITLE",
    "N08_DCS_IGNORE",
    "N08_APC_IGNORE",
    b"\x1b]0;N08_OSC_TITLE",
    b"\x1bPN08_DCS_IGNORE",
    b"\x1b_N08_APC_IGNORE",
)


def control_sequence_fixture(canary: Path) -> tuple[str, str]:
    """Return (raw pasted text, exact sanitized prompt) for the paste case.

    The raw text mixes terminal controls that must be consumed (CSI, C1 CSI,
    OSC, DCS, APC, C0, DEL), hidden bidi controls that must be dropped, CRLF
    and lone CR that must normalize to LF, and literal slash/shell-looking
    lines that must never execute as local commands.
    """
    raw = (
        "paste-start "
        "\x1b[31mRED_MARK\x1b[0m "
        "\u009b2JCSI_C1 "
        "\x1b]0;N08_OSC_TITLE\x07"
        "after-osc "
        "\x1bPN08_DCS_IGNORE\x1b\\"
        "\x1b_N08_APC_IGNORE\x1b\\"
        "\x03ETX_MARK\x7fDEL_MARK "
        "\u202eBIDI_IGNORE\u200e\u2066\ufeff"
        "unicode-\u96ea "
        "\r\nCRLF_LINE\rLONE_CR_LINE\r\n"
        "/quit\n"
        f"!touch {canary} ; $(touch {canary})\n"
        "safe-tail"
    )
    expected = (
        "paste-start "
        "RED_MARK "
        "CSI_C1 "
        "after-osc "
        "ETX_MARKDEL_MARK "
        "BIDI_IGNORE"
        "unicode-\u96ea "
        "\nCRLF_LINE\nLONE_CR_LINE\n"
        "/quit\n"
        f"!touch {canary} ; $(touch {canary})\n"
        "safe-tail"
    )
    return raw, expected


def assert_alive(s: Chat) -> None:
    assert not getattr(s, "_eof", False), (
        f"chat PTY closed unexpectedly; screen:\n{s.text[-900:]}"
    )
    try:
        os.kill(s.pid, 0)
    except ProcessLookupError as exc:
        raise AssertionError(f"chat exited unexpectedly; screen:\n{s.text[-900:]}") from exc


def wait_visible(s: Chat, *needles: str, timeout: float = 5.0) -> None:
    """Wait until the raw editor has consumed input and painted the draft."""
    deadline = time.monotonic() + timeout
    while True:
        text = s.text
        if all(needle in text for needle in needles):
            return
        if time.monotonic() >= deadline:
            raise AssertionError(("draft not visible", needles, text[-900:]))
        s.read(0.025)


def wait_requests(s: Chat, count: int, timeout: float = 8.0) -> None:
    """Wait for exactly `count` loopback inference POSTs, never more."""
    deadline = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < deadline:
        s.read(0.05)
    assert len(s.requests) == count, (
        "inference request count", len(s.requests), count, s.text[-900:],
    )


def assert_no_send(s: Chat, count: int, label: str) -> None:
    """Editing keys must not submit a request before an explicit Enter."""
    s.read(0.4)
    assert_alive(s)
    assert len(s.requests) == count, (
        label, "submitted before explicit Enter", len(s.requests), count,
    )


def last_user_content(request: dict) -> str:
    messages = request.get("messages")
    assert isinstance(messages, list) and messages, request
    last = messages[-1]
    assert isinstance(last, dict), last
    assert last.get("role") == "user", last
    content = last.get("content")
    assert isinstance(content, str), last
    return content


def assert_exact_prompt(request: dict, expected: str, label: str) -> None:
    """Check the authored prompt bytes, not normalized or marker-only text."""
    messages = request["messages"]
    matches = [
        message for message in messages
        if isinstance(message, dict)
        and message.get("role") == "user"
        and message.get("content") == expected
    ]
    assert len(matches) == 1, (label, "prompt duplicated or changed", messages)
    content = last_user_content(request)
    assert content == expected, (label, content, expected)
    encoded = content.encode("utf-8")
    assert encoded == expected.encode("utf-8"), (label, encoded, expected)
    assert b"\r" not in encoded, (label, "carriage return in submitted prompt", encoded)
    # No tool request may accompany these input-decoding turns.
    assert not request.get("tools"), (label, request.get("tools"))
    assert not any(
        message.get("tool_calls") or message.get("tool_call_id")
        for message in messages if isinstance(message, dict)
    ), (label, messages)


def test_multiline_key_requests() -> None:
    alt_prompt = "alt-first\nalt-second"
    csi_prompt = "csi-first\ncsi-second"
    turns = [["N08_ALT_REPLY"], ["N08_CSI_REPLY"], ["N08_PASTE_REPLY"]]
    with Chat(turns=turns, cols=80, rows=24) as s:
        assert_alive(s)
        assert len(s.requests) == 0, s.requests
        canary = s.root / "n08_unauthorized_command"
        raw_paste, paste_prompt = control_sequence_fixture(canary)

        # Alt+Enter: legacy xterm sends ESC CR.  ESC and CR stay contiguous so
        # the decoder recognizes one newline key, not Esc followed by Enter.
        s.send(b"alt-first" + ALT_ENTER + b"alt-second")
        wait_visible(s, "alt-first", "alt-second")
        assert_no_send(s, 0, "Alt+Enter")
        s.send(ENTER)
        wait_requests(s, 1)
        s.expect("N08_ALT_REPLY")
        assert_exact_prompt(s.requests[0], alt_prompt, "Alt+Enter")

        # A supported CSI modified Enter (Shift+Enter, Kitty 13;2u) inserts a
        # newline and never submits or leaks its escape bytes as text.
        s.send(b"csi-first" + CSI_SHIFT_ENTER + b"csi-second")
        wait_visible(s, "csi-first", "csi-second")
        assert_no_send(s, 1, "CSI modified Enter")
        s.send(ENTER)
        wait_requests(s, 2)
        s.expect("N08_CSI_REPLY")
        assert_exact_prompt(s.requests[1], csi_prompt, "CSI modified Enter")
        # The earlier request stays separate and unchanged.
        assert_exact_prompt(s.requests[0], alt_prompt, "Alt+Enter unchanged")

        # Bracketed multiline paste embeds CR/LF plus sanitized controls.  No
        # embedded newline, slash command, or shell-like text may submit or run.
        s.send(PASTE_START + raw_paste.encode("utf-8") + PASTE_END)
        wait_visible(s, "safe-tail")
        assert_no_send(s, 2, "bracketed multiline paste")
        assert not canary.exists(), "pasted shell text created the canary before Enter"
        for marker in RAW_EVENT_MARKERS:
            raw_marker = marker.encode("utf-8") if isinstance(marker, str) else marker
            assert raw_marker not in s.raw, (
                "unsanitized paste control reached the terminal", marker, s.raw[-2000:],
            )
        s.send(ENTER)
        wait_requests(s, 3)
        s.expect("N08_PASTE_REPLY")
        assert_alive(s)
        assert not canary.exists(), "pasted shell text created the canary on submit"
        assert_exact_prompt(s.requests[2], paste_prompt, "bracketed multiline paste")
        assert_exact_prompt(s.requests[0], alt_prompt, "Alt+Enter unchanged after paste")
        assert_exact_prompt(s.requests[1], csi_prompt, "CSI modified Enter unchanged after paste")

        content = last_user_content(s.requests[2])
        assert "/quit\n" in content, content
        for control in (
            "\x1b", "\x07", "\x03", "\x7f", "\u009b",
            "\u202e", "\u200e", "\u2066", "\ufeff",
        ):
            assert control not in content, (repr(control), content)
        assert "\r" not in content, repr(content)

        # The embedded /quit stayed literal text: chat is still running, exits
        # cleanly on a real command, and makes no extra inference request.
        s.read(0.2)
        assert s.quit() == 0, s.text[-900:]
        assert len(s.requests) == 3, s.requests


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(
            f"usage: python3 -B {sys.argv[0]} ./term-llm"
        )
    test_multiline_key_requests()
    print("OK: Alt+Enter, CSI modified Enter, and bracketed multiline paste "
          "decode exactly with no send before Enter")


if __name__ == "__main__":
    main()
