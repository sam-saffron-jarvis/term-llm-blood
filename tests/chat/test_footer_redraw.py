#!/usr/bin/env python3
"""Exercise the live composer and footer through clear, redraw, and resize."""

from footer_fixture import Footer


DRAFT = "how man"
PLACEHOLDER = "Type a message..."
FULL = "developer · qwen3.5:9b · tools:7"
NARROW = "developer · qwen3.5:9b"
TOOLS = "read_file,write_file,edit_file,glob,grep,shell,ask_user"
OLD_HINTS = (
    "enter send",
    "ctrl+o inspect",
    "ctrl+e expand",
    "ctrl+p palette",
    "ctrl+h help",
    "ctrl+n new session",
    "ctrl+k clear",
    "ctrl+c quit",
)


def expect(f, cols, rows, text, x, status):
    prompt = "❯ " + text
    rule = "─" * cols
    v = f.wait(
        lambda v: (
            len(v.lines) == rows
            and v.lines[-4:] == [rule, prompt, rule, status]
            and v.visible
            and (v.x, v.y) == (x, rows - 3)
        )
    )
    assert v.status == status, v.lines
    assert not any(
        "developer ·" in line or line.startswith("❯ ") for line in v.lines[:-4]
    ), v.lines
    assert sum(line.startswith("──") for line in v.lines) == 2, v.lines
    screen = "\n".join(v.lines).lower()
    assert not any(hint in screen for hint in OLD_HINTS), v.lines
    assert screen.count(DRAFT) == int(text == DRAFT), v.lines


def main():
    args = ("@developer", "--tools", TOOLS)
    with Footer(cols=80, rows=16, args=args) as f:
        expect(f, 80, 16, PLACEHOLDER, 2, FULL)
        f.send(DRAFT)
        expect(f, 80, 16, DRAFT, 9, FULL)

        # Pinned Go keys.go binds Ctrl+L to the model picker. Opening and
        # dismissing it preserves the draft and the exact editor cursor.
        f.send("\x0c")
        f.wait(lambda v: any("Select Model" in line for line in v.lines))
        f.send("\x1b")
        expect(f, 80, 16, DRAFT, 9, FULL)
        f.send("\x1b[D")
        expect(f, 80, 16, DRAFT, 8, FULL)
        f.resize(25, 12)
        expect(f, 25, 12, DRAFT, 8, NARROW)

        f.send("\x1b")  # Escape discards the draft without submitting it.
        expect(f, 25, 12, PLACEHOLDER, 2, NARROW)
        f.send("\x0c")
        f.wait(lambda v: any("Select Model" in line for line in v.lines))
        f.resize(80, 18)
        f.wait(lambda v: len(v.lines) == 18 and any("Select Model" in line for line in v.lines))
        f.send("\x1b")
        expect(f, 80, 18, PLACEHOLDER, 2, FULL)
        assert not f.requests, f.requests


if __name__ == "__main__":
    main()
