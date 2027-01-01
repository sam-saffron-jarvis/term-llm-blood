#!/usr/bin/env python3
"""Keep the chat draft across Ctrl+O inspector visits.

Run with: python3 -B tests/chat/test_inspect_draft.py ./term-llm
"""

import time

from chat_driver import Chat


CTRL_O = "\x0f"
ESC = "\x1b"
ENTER = "\r"


def wait_requests(s, count, timeout=5):
    deadline = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < deadline:
        s.read(0.025)
    assert len(s.requests) == count, (len(s.requests), count, s.text[-900:])


def main():
    seed = "seed the conversation"
    # Contains panel shortcut letters (q closes, j/k move, e expands) along
    # with spaces and punctuation so a leaked key or truncated draft is caught.
    draft = "keep q j k e r draft /intact 42"
    turns = [["Seed reply"], ["Final reply"]]

    with Chat(turns=turns) as s:
        s.send(seed + ENTER)
        s.expect("Seed reply")
        wait_requests(s, 1)

        s.send(draft)
        s.expect("draft /intact 42")
        s.read(0.15)
        assert len(s.requests) == 1, s.requests

        # Opening the inspector with Ctrl+O must not submit or clear the draft.
        s.send(CTRL_O)
        s.expect("Inspector")
        s.read(0.15)
        assert len(s.requests) == 1, s.requests

        # q closes the inspector. It is a panel key, not text for the draft.
        s.send("q")
        s.read(0.2)
        assert len(s.requests) == 1, s.requests

        # Reopen and leave with Esc; the draft must survive both round trips.
        s.send(CTRL_O)
        s.expect("Inspector")
        s.read(0.15)
        assert len(s.requests) == 1, s.requests
        s.send(ESC)
        s.read(0.2)
        assert len(s.requests) == 1, s.requests

        # Submitting sends exactly the untouched draft.
        s.send(ENTER)
        wait_requests(s, 2)
        s.expect("Final reply")
        assert len(s.requests) == 2, s.requests
        messages = s.requests[1]["messages"]
        assert messages[-1] == {"role": "user", "content": draft}, messages
        assert [m["content"] for m in messages if m["role"] == "user"] == [
            seed,
            draft,
        ], messages

        # /quit is not executed while Go is still streaming the response.
        s.expect_idle()
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    main()
    print("OK: Ctrl+O inspector preserves the chat draft and submits it unchanged")
