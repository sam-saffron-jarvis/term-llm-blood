"""Check grapheme editing against the physical cursor in the chat PTY."""

from footer_fixture import Footer


def main():
    rows = 16
    prompt_y = rows - 3
    status = "qwen3.5:9b"
    draft = "A界e\u0301Z"
    left, right, backspace = "\x1b[D", "\x1b[C", "\x7f"

    with Footer(cols=80, rows=rows) as f:

        def expect(text, x):
            line = "❯ " + text
            v = f.wait(
                lambda v: (
                    v.visible
                    and (v.x, v.y) == (x, prompt_y)
                    and v.lines[prompt_y] == line
                )
            )
            assert v.status == status, (text, x, v.status)

        def press(key, text, x):
            f.send(key)
            expect(text, x)

        expect("Type a message...", 2)
        # After the two prompt cells: A = 1, 界 = 2, e + acute = 1, Z = 1.
        press(draft, draft, 7)
        press(left, draft, 6)  # before Z
        press(left, draft, 5)  # before the whole combining grapheme
        press(left, draft, 3)  # before the wide glyph
        press(right, draft, 5)
        press("\x01", draft, 2)  # Ctrl+A from mid-line
        press(right, draft, 3)
        press("\x1b[H", draft, 2)  # Home key from mid-line
        press(right, draft, 3)
        press(right, draft, 5)
        press(right, draft, 6)
        # Pinned Go's textarea keeps the base letter when Backspace removes
        # its final combining mark; a second Backspace then removes the base.
        press(backspace, "A界eZ", 6)
        press(backspace, "A界Z", 5)
        press(backspace, "AZ", 3)  # remove both cells of the wide glyph
        assert not f.requests


if __name__ == "__main__":
    main()
