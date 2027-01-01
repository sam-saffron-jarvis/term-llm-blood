"""Ctrl+Up/Down walk authored prompt rows, not soft wraps or the draft."""

import time

from chat_driver import Chat


def expect_new(chat, offset, text):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and text.encode() not in chat.raw[offset:]:
        chat.read(0.03)
    assert text.encode() in chat.raw[offset:], (text, chat.text[-900:])


def main():
    first = "older authored prompt"
    second = "newer authored prompt"
    paragraphs = ["\n\n".join(f"reply {n} row {i}" for i in range(14)) for n in (1, 2)]
    with Chat(args=("--no-search",), turns=[[p] for p in paragraphs] + [["jump draft accepted"]],
              cols=70, rows=12) as chat:
        for i, prompt in enumerate((first, second), 1):
            chat.send(prompt + "\r")
            chat.expect(f"reply {i} row 13")
            chat.expect_idle()
        chat.send(b"draftX\x02")
        chat.expect("draftX")
        offset = len(chat.raw)
        chat.send(b"\x1b[1;5A")  # xterm Ctrl+Up
        expect_new(chat, offset, second)
        offset = len(chat.raw)
        chat.send(b"\x1b[57352;5u")  # Kitty Ctrl+Up
        expect_new(chat, offset, first)
        offset = len(chat.raw)
        chat.send(b"\x1b[1;5B")  # xterm Ctrl+Down
        expect_new(chat, offset, second)
        assert len(chat.requests) == 2
        chat.send(b"!\r")
        chat.expect("jump draft accepted")
        chat.expect_idle()
        assert chat.requests[2]["messages"][-1]["content"] == "draft!X"
        assert chat.quit() == 0


if __name__ == "__main__":
    main()
