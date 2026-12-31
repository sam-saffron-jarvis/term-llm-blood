"""Check the chat footer and physical caret across a gated mock stream."""

import re

from footer25_fixture import Footer


COLS, ROWS = 80, 16
IDENTITY = "qwen3.5:9b"
DRAFT = "unfinished draft"


def streaming(v, phase):
    # Braille spinner frames occupy one cell. Neither the frame nor the elapsed
    # seconds need to be constant between paints.
    return (
        len(v.status) == COLS
        and re.fullmatch(
            rf"{re.escape(IDENTITY)} +[\u2800-\u28ff]  {phase} \d+(?:m ?\d+)?s",
            v.status,
        )
        is not None
    )


def composer(v, text, x):
    return v.lines[-3] == f"❯ {text}" and (v.x, v.y, v.visible) == (x, ROWS - 3, True)


def main():
    with Footer(cols=COLS, rows=ROWS) as f:
        f.wait(lambda v: v.status == IDENTITY and composer(v, "Type a message...", 2))
        f.send("hello\r")
        f.wait(lambda v: streaming(v, "Thinking"))

        f.send(DRAFT)
        end = 2 + len(DRAFT)
        f.wait(lambda v: streaming(v, "Thinking") and composer(v, DRAFT, end))
        f.send("\x1b[D")
        caret = end - 1
        f.wait(lambda v: streaming(v, "Thinking") and composer(v, DRAFT, caret))

        f.release()
        f.wait(lambda v: streaming(v, "Responding") and composer(v, DRAFT, caret))

        f.finish()
        f.wait(lambda v: v.status == IDENTITY and composer(v, DRAFT, caret))
        assert len(f.requests) == 1, f.requests


if __name__ == "__main__":
    main()
