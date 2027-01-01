#!/usr/bin/env python3
"""Only the exact live allowlist executes while a provider reply is active."""

from chat_driver import Chat

with Chat(turns=[["stream first", "stream middle", "stream complete"], ["next reply"]],
          start=.12, gap=.85, cols=104) as chat:
    chat.send("begin stream\r")
    chat.expect("stream first")
    assert len(chat.requests) == 1
    model = chat.requests[0]["model"]

    # This is an exact local command. Its raw argument keeps interior spaces,
    # and its notice appears while the current provider request is still live.
    chat.send("/UsEr Ada   Lovelace\r")
    since = len(chat.text)
    chat.expect("New turns attributed to Ada   Lovelace.")
    assert "stream complete" not in chat.text[since:]

    # A provider-changing command must not silently execute, be dispatched
    # after the reply, or leak into the next request as a steering message.
    chat.send("/model fixture-blocked\r")
    chat.expect("Cannot run /model while streaming.")
    assert len(chat.requests) == 1
    chat.send(b"\x15")  # Ctrl+U clears this retained single-line draft.

    chat.send(b"\x10")  # same palette while busy, filtered to local commands
    chat.expect("Commands")
    chat.send("help\r")
    chat.expect("Slash commands")
    chat.send(b"\x1b")  # close help, not the provider stream
    chat.expect("stream complete")
    chat.read(1.1)  # allow the last SSE frame to finish
    assert len(chat.requests) == 1

    chat.send("next authored prompt\r")
    chat.expect("next reply")
    assert len(chat.requests) == 2
    assert chat.requests[-1]["model"] == model
    joined = str(chat.requests[-1]["messages"])
    assert "fixture-blocked" not in joined and "/UsEr" not in joined
    assert chat.requests[-1]["messages"][-1]["content"] == "next authored prompt"
    # The text is visible before the final SSE frame. Explicit quit settles
    # the reply and exits instead of being lost or sent as steering.
    assert chat.quit() == 0
