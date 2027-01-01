#!/usr/bin/env python3
"""Run from stage: python3 -B tests/chat/test_footer_no_color.py /path/to/term-llm."""

import os
from unittest.mock import patch

from footer_fixture import Footer


COLS, ROWS = 80, 16
TOOLS = "read_file,write_file,edit_file,glob,grep,shell,ask_user"
STATUS = "developer · qwen3.5:9b · tools:7"
RULE = "─" * COLS


def check_footer(view, composer):
    assert view.lines[-4:] == [RULE, composer, RULE, STATUS], view.lines[-4:]
    assert view.status == STATUS, view.status


def main():
    args = ("--tools", TOOLS, "@developer")
    with (
        patch.dict(os.environ, {"NO_COLOR": "true"}),
        Footer(cols=COLS, rows=ROWS, args=args, color=False) as f,
    ):
        idle = f.wait(
            lambda v: v.status == STATUS and v.visible and (v.x, v.y) == (2, ROWS - 3)
        )
        check_footer(idle, "❯ Type a message...")

        f.send("how man")
        typed = f.wait(
            lambda v: (
                v.lines[-3] == "❯ how man" and v.visible and (v.x, v.y) == (9, ROWS - 3)
            )
        )
        check_footer(typed, "❯ how man")

        f.send("\x1b[D")
        moved = f.wait(
            lambda v: (
                v.lines[-3] == "❯ how man" and v.visible and (v.x, v.y) == (8, ROWS - 3)
            )
        )
        check_footer(moved, "❯ how man")
        assert not f.requests, f.requests


if __name__ == "__main__":
    main()
