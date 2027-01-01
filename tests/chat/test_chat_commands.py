#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_chat_commands.py ./term-llm."""

from chat_driver import Chat


def message(role, content):
    return {"role": role, "content": content}


def contents(request):
    return [m["content"] for m in request["messages"]]


answers = [
    "Ready",
    "Still here",
    "Brief reply",
    "Fresh reply",
    "Switched reply",
    "Repeat reply",
    "Alive reply",
]

with Chat(turns=[[answer] for answer in answers], gap=0) as s:
    s.send("hello\r")
    s.expect(answers[0])
    assert len(s.requests) == 1, s.requests
    initial_model = s.requests[0]["model"]
    assert initial_model, s.requests[0]
    s.read(.1)

    # /help lists only the supported subset; Esc closes it without sending.
    s.send("/help\r")
    s.expect("/system")
    help_text = s.text
    for command in ("/help", "/system", "/model", "/new", "/quit", "/resume"):
        assert command in help_text, (command, help_text)
    for unsupported in ("/handover", "/worktree"):
        assert unsupported not in help_text, (unsupported, help_text)
    s.send(b"\x1b")
    s.read(.15)
    assert len(s.requests) == 1, s.requests

    s.send("/resume #1\r")
    s.expect("session storage is disabled; cannot resume")
    assert len(s.requests) == 1, s.requests

    s.send("after help\r")
    s.expect(answers[1])
    assert len(s.requests) == 2, s.requests
    assert s.requests[1]["messages"][-1] == message("user", "after help")
    s.read(.1)

    # /system sets the system prompt for later requests.
    system = "Be brief."
    s.send(f"/system {system}\r")
    s.send("system check\r")
    s.expect(answers[2])
    assert len(s.requests) == 3, s.requests
    messages = s.requests[2]["messages"]
    assert messages[0] == message("system", system), messages
    assert messages[-1] == message("user", "system check"), messages
    assert [m for m in messages if m["role"] == "system"] == [
        message("system", system)
    ], messages
    s.read(.1)

    # /new clears the conversation while keeping the selected model.
    s.send("/new\r")
    s.send("fresh check\r")
    s.expect(answers[3])
    assert len(s.requests) == 4, s.requests
    request = s.requests[3]
    assert request["model"] == initial_model, request["model"]
    kept = [m for m in request["messages"] if m["role"] != "system"]
    assert kept == [message("user", "fresh check")], request["messages"]
    assert len([m for m in request["messages"] if m["role"] == "system"]) <= 1
    joined = "\n".join(contents(request))
    for stale in ("hello", "after help", "system check", answers[1], answers[2]):
        assert stale not in joined, (stale, request["messages"])
    s.read(.1)

    # /model switches the model on the wire and is not itself sent as a turn.
    new_model = "fixture2"
    s.send(f"/model ollama:{new_model}\r")
    s.send("model check\r")
    s.expect(answers[4])
    assert len(s.requests) == 5, s.requests
    request = s.requests[4]
    assert request["model"] == new_model, request["model"]
    assert [m for m in request["messages"] if m["role"] == "user"] == [
        message("user", "fresh check"),
        message("user", "model check")
    ], request["messages"]
    s.read(.1)

    s.send("model repeat\r")
    s.expect(answers[5])
    assert len(s.requests) == 6, s.requests
    assert s.requests[5]["model"] == new_model, s.requests[5]

    # Unknown slash commands stay local and are never sent to the model.
    s.send("/frobnicate\r")
    s.read(.3)
    assert len(s.requests) == 6, s.requests
    assert all(
        "/frobnicate" not in content
        for request in s.requests
        for content in contents(request)
    ), s.requests
    s.read(.1)

    s.send("alive\r")
    s.expect(answers[6])
    assert len(s.requests) == 7, s.requests
    assert s.requests[6]["model"] == new_model, s.requests[6]
    assert s.requests[6]["messages"][-1] == message("user", "alive")
    assert all(
        "/frobnicate" not in content
        for request in s.requests
        for content in contents(request)
    ), s.requests
    s.read(.1)

    # Slash quit exits cleanly without sending another request.
    s.send("/quit\r")
    assert s.finish(timeout=5) == 0, s.text
    assert len(s.requests) == 7, s.requests

print("OK: chat help, system, new, model switch, unknown commands, and quit")
