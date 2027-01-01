"""Global live shortcuts stay local, and idle-only shortcuts cannot reconfigure a live turn."""

from chat_driver import Chat


CSI = b"\x1b["


def main():
    slow = ["live-keyboard-opening"] + [" live text"] * 90
    with Chat(args=("--no-search", "--no-session"), turns=[slow, ["draft reply"]],
              gap=0.06, cols=108, env={"SSH_CONNECTION": "fixture"}) as chat:
        chat.send(b"live test\r")
        chat.expect("live-keyboard-opening")
        chat.send(b"typed ahead\x02")
        chat.send(b"\x0c\x13\x14\x0e\x02\x0b")  # model/web ignored; Ctrl+T/N/K fall through to editor
        chat.read(0.15)
        for marker in (b"Select Model", b"Web search is disabled", b"MCP Quick Start", b"Started a new session"):
            assert marker not in chat.raw, (marker, chat.text[-900:])
        chat.send(b"\x12")  # Ctrl+R reaches the local model effort handler.
        chat.expect("does not expose switchable reasoning efforts")
        chat.send(CSI + b"Z")  # Global Shift+Tab with no implicit yolo.
        chat.expect("Approval mode will change after this turn")
        chat.send(b"\x19")
        chat.expect("Copied latest response")
        assert b"\x1b]52;c;" in chat.raw
        chat.send(CSI + b"47;5u")
        chat.expect("Help")
        chat.send(b"z\x1b")  # Help dismisses; neither key edits the draft or stops inference.
        chat.read(0.12)  # A standalone Escape must time out before the next key.
        chat.send(b"\x0f")
        chat.expect("Inspector")
        chat.send(b"q")
        chat.send(CSI + b"57352;5u" + CSI + b"1;5B")  # both prompt jump encodings
        chat.expect("Guardian unavailable; using prompt mode", timeout=10)
        assert len(chat.requests) == 1, chat.requests
        chat.send(b"X\r")
        chat.expect("draft reply")
        chat.expect_idle()
        # Ctrl+T is transpose while live; Ctrl+K deletes to the end rather
        # than clearing the conversation. Neither opens its idle picker.
        content = chat.requests[1]["messages"][-1]["content"]
        assert content == "typed ahedX", content
        assert chat.quit() == 0


if __name__ == "__main__":
    main()
