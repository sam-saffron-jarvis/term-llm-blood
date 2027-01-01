#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_footer_collapse.py PATH_TO_EXE."""

from footer_fixture import Footer


ROWS = 16
TOOLS = "read_file,write_file,edit_file,glob,grep,shell,ask_user"
IDENTITY = "developer · qwen3.5:9b"
FULL = IDENTITY + " · tools:7"


def expect_footer(f, cols, status, composer, x):
    rule = "─" * cols
    f.wait(
        lambda v: (
            v.status == status
            and v.lines[-4:-1] == [rule, composer, rule]
            and (v.x, v.y, v.visible) == (x, ROWS - 3, True)
        )
    )


def check_resize_collapse():
    with Footer(cols=32, rows=ROWS, args=("--tools", TOOLS, "@developer")) as f:
        expect_footer(f, 32, FULL, "❯ Type a message...", 2)
        f.send("how man")
        expect_footer(f, 32, FULL, "❯ how man", 9)

        for cols, status in ((31, IDENTITY), (20, "developer · qwen3.5"), (128, FULL)):
            f.resize(cols, rows=ROWS)
            expect_footer(f, cols, status, "❯ how man", 9)

        f.send("y")
        expect_footer(f, 128, FULL, "❯ how many", 10)
        assert not f.requests, f.requests


if __name__ == "__main__":
    check_resize_collapse()
    print("OK: developer footer collapses and restores without moving the draft cursor")
