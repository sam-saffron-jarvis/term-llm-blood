"""Help variants, cancellation precedence and draft isolation through a PTY."""

from chat_driver import Chat


HELP_KEYS = (
    b"\x08",             # legacy Ctrl+H
    b"\x1f",             # legacy Ctrl+/ or Ctrl+_
    b"\x1b[47;5u",       # Kitty Ctrl+/
    b"\x1b[63;6u",       # Kitty Ctrl+Shift+?
    b"\x1b[1047::47;5u", # base-layout slash in Kitty's alternate key codes
    b"\x1b[27;5;95~",    # xterm Ctrl+_
)


def main():
    with Chat(args=("--no-search",), turns=[["keyboard state reply"], ["fresh thread reply"]]) as chat:
        chat.send(b"draft\x02")
        for index, key in enumerate(HELP_KEYS):
            start = len(chat.raw)
            chat.send(key)
            chat.read(0.15)
            assert b"Help" in chat.raw[start:], (key, chat.text[-900:])
            chat.send(b"z" + (b"\x03" if index == 0 else b"\x1b"))
            chat.read(0.15)
            assert not chat.requests
        # Inspector, unlike Help, is a child view: Ctrl+C and Ctrl+P do not
        # arm exit or close it. Its q still returns to the unchanged draft.
        chat.send(b"\x0f")
        chat.expect("Inspector")
        chat.send(b"\x03\x03\x10")
        chat.read(0.15)
        assert not chat._eof and not chat.requests
        chat.send(b"q")
        # A session shortcut cannot silently discard an unrelated draft.
        chat.send(b"\x0e\x0b")
        chat.expect("Draft kept.")
        # Ctrl+D deletes forward and does not exit with an empty draft.
        chat.send(b"\x04X\r")
        chat.expect("keyboard state reply")
        assert chat.requests[0]["messages"][-1]["content"] == "drafX"
        chat.expect_idle()
        chat.send(b"\x0e")
        chat.expect("Started a new session.")
        chat.send(b"fresh prompt\r")
        chat.expect("fresh thread reply")
        chat.expect_idle()
        assert [m["content"] for m in chat.requests[1]["messages"] if m["role"] == "user"] == ["fresh prompt"]
        chat.send(b"\x04\x03")
        chat.expect("Press Ctrl-C again to exit.")
        # Movement disarms a pending exit even when there is no draft to edit.
        chat.send(b"\x02\x03")
        chat.read(0.15)
        assert not chat._eof, chat.text[-900:]
        chat.send(b"\x03")
        assert chat.finish() == 0


if __name__ == "__main__":
    main()
