#!/usr/bin/env python3
"""Check physical caret movement and one submission from the chat prompt."""

import sys

from footer25_fixture import Footer


ROWS = 16
PROMPT_Y = ROWS - 3


def caret(f, text, x):
    return f.wait(
        lambda v: (
            v.lines[PROMPT_Y] == f"❯ {text}"
            and (v.x, v.y, v.visible) == (x, PROMPT_Y, True)
        )
    )


def check():
    with Footer(rows=ROWS) as f:
        idle = caret(f, "Type a message...", 2).status
        f.send("Pexars")
        caret(f, "Pexars", 8)

        # Each move leaves the prompt text unchanged; only the caret can
        # satisfy these waits. Delete removes the character under the caret.
        for key, text, x in (
            ("\x1b[D", "Pexars", 7),  # Left
            ("\x1b[C", "Pexars", 8),  # Right
            ("\x1b[H", "Pexars", 2),  # Home
            ("\x1b[C", "Pexars", 3),
            ("\x1b[C", "Pexars", 4),
            ("\x1b[3~", "Pears", 4),  # Delete
            ("\x1b[F", "Pears", 7),  # End
        ):
            f.send(key)
            caret(f, text, x)
        assert not f.requests, f.requests

        f.send("\r")
        f.wait(lambda v: "Thinking " in v.status and bool(f.requests))
        assert len(f.requests) == 1, f.requests
        f.release()
        f.wait(lambda v: "Responding " in v.status)
        f.finish()
        f.wait(
            lambda v: (
                v.status == idle
                and v.lines[PROMPT_Y] == "❯ Type a message..."
                and (v.x, v.y, v.visible) == (2, PROMPT_Y, True)
            )
        )
        assert len(f.requests) == 1, f.requests


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 {sys.argv[0]} EXE")
    check()
    print("OK: chat editing keeps the caret visible and submits once")
