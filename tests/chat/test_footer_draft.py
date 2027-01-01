"""Run with python3 -B tests/chat/test_footer_draft.py /path/to/term-llm."""

from footer_fixture import Footer


COLS, ROWS = 128, 18
TOOLS = "read_file,write_file,edit_file,glob,grep,shell,ask_user"
STATUS = "developer · qwen3.5:9b · tools:7"
DIVIDER = "─" * COLS


def expect_footer(f, prompt, x):
    y = ROWS - 3
    v = f.wait(
        lambda v: (
            v.visible
            and (v.x, v.y) == (x, y)
            and v.lines[y : y + 1] == [prompt]
            and v.status == STATUS
        )
    )
    assert v.lines[y - 1 : y + 3] == [DIVIDER, prompt, DIVIDER, STATUS], v.lines
    assert not f.requests, f.requests


def main():
    args = ("--tools", TOOLS, "@developer")
    with Footer(cols=COLS, rows=ROWS, args=args, model="qwen3.5:9b", color=True) as f:
        expect_footer(f, "❯ Type a message...", 2)
        f.send("how man")
        expect_footer(f, "❯ how man", 9)
        f.send("\x1b[D")
        expect_footer(f, "❯ how man", 8)
        f.send("\x7f")
        expect_footer(f, "❯ how mn", 7)


if __name__ == "__main__":
    main()
