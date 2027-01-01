#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_footer_two_turns.py /path/to/term-llm."""

from footer_fixture import Footer


MODEL = "qwen3.5:9b"
COMPOSER = 16 - 3
PLACEHOLDER = "❯ Type a message..."
REPLY = "Pears are ripe."


def reply_count(view):
    return sum(REPLY in line for line in view.lines[:COMPOSER])


def idle(view):
    return view.status == MODEL and view.lines[COMPOSER] == PLACEHOLDER


def check():
    with Footer(cols=80, rows=16, model=MODEL) as f:
        f.wait(idle)
        assert len(f.requests) == 0, f.requests

        for turn, draft in enumerate(
            ("Are the pears ripe?", "Are they still ripe?"), 1
        ):
            f.send(draft)
            f.wait(lambda v: v.lines[COMPOSER] == f"❯ {draft}")
            f.send("\r")
            if turn == 1:
                f.wait(lambda v: "Thinking" in v.status)
                f.release()
                f.wait(lambda v: "Responding" in v.status and reply_count(v) == 1)
                f.finish()
            # The gates stay open for turn two. Its identical reply must add
            # another row so the previous idle frame cannot satisfy this wait.
            f.wait(lambda v: idle(v) and reply_count(v) == turn)
            assert len(f.requests) == turn, f.requests


if __name__ == "__main__":
    check()
    print("OK: two chat turns restore the idle footer and clear the draft")
