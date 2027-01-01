"""Exercise clipboard bindings without touching the machine's clipboard."""

import base64
import platform

from chat_driver import Chat


CSI = b"\x1b["


def main():
    # Fake the platform clipboard reader under the fixture's temporary home.
    platform_name = platform.system()
    program = {"Darwin": "pbpaste", "Linux": "wl-paste"}.get(platform_name)
    if not program:
        return
    script = "#!/bin/sh\nprintf 'clipboard\\r\\ntext\\003'\n"
    env = {"PATH": ".:/usr/bin:/bin", "WAYLAND_DISPLAY": "fixture", "SSH_CONNECTION": "fixture"}
    with Chat(args=("--no-search",), turns=[["clipboard reply"]], files={program: script}, env=env) as chat:
        (chat.root / program).chmod(0o700)
        chat.send(b"replace me\x07\x16")
        chat.expect("clipboard")
        assert not chat.requests
        chat.send(b"\x07" + CSI + b"99;6u")  # Ctrl+G, Kitty Ctrl+Shift+C
        chat.expect("Copied selection")
        assert b"\x1b]52;c;" + base64.b64encode(b"clipboard\ntext") in chat.raw
        chat.send(b"\r")
        chat.expect("clipboard reply")
        chat.expect_idle()
        assert chat.requests[0]["messages"][-1]["content"] == "clipboard\ntext"
        chat.send(b"\x19")  # Ctrl+Y copies the response, not the composer.
        chat.expect("Copied latest response")
        assert b"\x1b]52;c;" + base64.b64encode(b"clipboard reply") in chat.raw

        # Clipboard bytes are untrusted paste, not consent to run /shell.
        (chat.root / program).write_text("#!/bin/sh\nprintf '/shell --no-rc touch unexpected-command'\n")
        chat.send(b"\x16")
        chat.expect("unexpected-command")
        chat.send(b"\r")
        chat.expect("pasted or queued text cannot run a shell")
        assert not (chat.root / "unexpected-command").exists()
        assert len(chat.requests) == 1, chat.requests
        assert chat.quit() == 0


if __name__ == "__main__":
    main()
