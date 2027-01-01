"""Exercise the chat textarea with real legacy, xterm and Kitty key events."""

from chat_driver import Chat


ESC = b"\x1b"
CSI = ESC + b"["
CTRL_LEFT = CSI + b"1;5D"
CTRL_SHIFT_LEFT = CSI + b"1;6D"
SHIFT_RIGHT = CSI + b"1;2C"
CTRL_HOME = CSI + b"1;5H"
CTRL_END = CSI + b"57357;5u"


def main():
    with Chat(args=("--no-search",), turns=[["keyboard-edited reply"], ["keyboard-selected reply"]]) as chat:
        # Word motion/deletion, case changes, selecting a word, and replacing it.
        chat.send(b"one two three" + CTRL_LEFT + ESC + b"d" + ESC + b"b" + ESC + b"u")
        chat.send(CTRL_SHIFT_LEFT + b"go" + CSI + b"F" + b"\x17four")
        # Ctrl+J, Kitty Alt+Enter and xterm Shift+Enter all insert a newline.
        # Move through the entire input, not just the physical line.
        chat.send(b"\nnext" + CSI + b"57345;3u" + b"third" + CSI + b"27;2;13~" + b"last")
        chat.send(CTRL_HOME + SHIFT_RIGHT * 3 + b"First" + CTRL_END)
        # A release is not a press: this must neither submit nor alter the draft.
        chat.send(CSI + b"13;1:3u")
        chat.read(0.25)
        assert not chat.requests, chat.requests
        chat.send(b"\r")
        chat.expect("keyboard-edited reply")
        assert chat.requests[0]["messages"][-1]["content"] == "First four\nnext\nthird\nlast"

        # Raw Ctrl+G selects all; paste replaces the selection. Trailing
        # backslash+Enter is another continuation, not a provider request.
        chat.send(b"discard this\x07\x1b[200~keep this\x1b[201~\\\rmore")
        chat.read(0.25)
        assert len(chat.requests) == 1, chat.requests
        chat.send(b"\r")
        chat.expect("keyboard-selected reply")
        chat.expect_idle()
        assert chat.requests[1]["messages"][-1]["content"] == "keep this\nmore"
        # Disambiguation is negotiated for the live screen, then restored on exit.
        assert b"\x1b[>1u" in chat.raw and b"\x1b[>4;2m" in chat.raw
        assert chat.quit() == 0
        assert b"\x1b[<1u" in chat.raw and b"\x1b[>4m" in chat.raw


if __name__ == "__main__":
    main()
