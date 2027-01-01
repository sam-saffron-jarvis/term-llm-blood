#!/usr/bin/env python3
"""Registry aliases, popup keys, exact prompt routing and local diagnostics."""

from chat_driver import Chat

ESC = b"\x1b"
DOWN = b"\x1b[B"
UP = b"\x1b[A"

with Chat(turns=[["path reply"], ["ordinary slash reply"]], cols=104) as chat:
    # Typing "/" renders the Go-style rounded-border slash menu with active
    # marker and range indicator above the composer.
    chat.send("/")
    chat.expect("╭")
    chat.expect("❯ /stop")
    chat.expect("1–10 of ")
    chat.expect("╰")
    chat.send(ESC)
    chat.read(.1)
    chat.send(ESC)
    chat.read(.1)

    # Go Escape hides completion before clearing the composer; after it
    # closes, Enter resolves this ambiguous spelling rather than picking one.
    chat.send("/re")
    chat.expect("/redo")
    chat.expect("/resume")
    chat.send(ESC)
    chat.read(.12)
    chat.send("\r")
    chat.expect("Ambiguous command: /re")
    chat.expect("Did you mean: /redo, /resume, /reload?")
    assert not chat.requests

    # Complete a subcommand with Tab without running it. Escape twice closes
    # the popup (if still open), then clears the draft. Select with arrows.
    chat.send("/goal ")
    chat.expect("/goal set")
    chat.expect("/goal status")
    chat.send(DOWN)
    chat.send(UP)
    chat.send(DOWN)
    chat.send("\t")
    chat.expect("❯ /goal status")
    assert not chat.requests
    chat.send(ESC)
    chat.read(.12)
    chat.send(ESC)
    chat.read(.12)

    # Ctrl+P uses the same catalog without replacing a pre-existing draft.
    chat.send("draft preserved")
    chat.send(b"\x10")
    chat.expect("Commands")
    chat.send("help\r")
    chat.expect("Slash commands")
    chat.send(ESC)
    chat.expect("draft preserved")
    chat.send(ESC)
    chat.read(.12)

    # A nonmatching token in the explicit palette is local feedback, not a
    # request. Typing the same token directly (below) is a normal prompt.
    chat.send(b"\x10")
    chat.expect("Commands")
    chat.send("frobnicate\r")
    chat.expect("Unknown command: /frobnicate")
    chat.expect("Type /help for available commands.")
    assert not chat.requests

    # The absolute path and an unmatched command token are both normal input
    # (Go's isSlashCommandLike returns false), not errors or a modal trap.
    for prompt, reply in [("/tmp/foo inspect this", "path reply"), ("/frobnicate", "ordinary slash reply")]:
        chat.send(prompt + "\r")
        chat.expect(reply)
        assert chat.requests[-1]["messages"][-1] == {"role": "user", "content": prompt}
        chat.read(.15)

    chat.send("/H\r")
    chat.expect("Slash commands")
    chat.send(ESC)
    chat.read(.12)
    chat.send("/EXIT\r")
    assert chat.finish(timeout=5) == 0, chat.text[-1200:]
    assert len(chat.requests) == 2
