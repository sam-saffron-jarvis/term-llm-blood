#!/usr/bin/env python3
"""Chat spawn_agent approval and child replay through the synthetic fixture:
python3 -B tests/tools/test_tools_agent.py ./term-llm.

Selecting --tools spawn_agent advertises spawn_agent plus its wait/continue/
cancel/list controls. A model-issued spawn_agent call must show an interactive
Allow prompt with the exact arguments before any child request reaches the
loopback fixture. Approving with y runs the builtin developer child against
the same provider with no tools; its stub reply is replayed to the parent with
the stable tool-call id, and the parent finishes normally.
"""

import json
import time

from chat_driver import Chat


CALL_ID = "c1"
PROMPT = "Please delegate a tiny task."
AGENT_ARGS = {
    "agent_name": "developer",
    "prompt": "Reply with CHILD_OK.",
    "wait": 60,
}
CHILD_REPLY = "CHILD_OK"
FINAL = "Final OK"
CONTROLS = ("spawn_agent", "wait_agent", "continue_agent", "cancel_agent", "list_agents")


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def check_tools(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    assert set(CONTROLS) <= set(tools), sorted(tools)
    spawn = tools["spawn_agent"]
    assert spawn.get("description"), spawn
    schema = spawn.get("parameters") or {}
    assert schema.get("type") == "object", schema
    assert schema.get("additionalProperties") is False, schema
    properties = schema.get("properties") or {}
    assert properties.get("agent_name", {}).get("type") == "string", schema
    assert properties.get("prompt", {}).get("type") == "string", schema
    assert schema.get("required") == ["agent_name", "prompt"], schema
    wait = properties.get("wait") or {}
    assert wait.get("type") == "integer", schema
    assert wait.get("minimum") == 0, schema
    assert wait.get("maximum") == 3600, schema
    for name in CONTROLS[1:]:
        control = tools[name].get("parameters") or {}
        assert control.get("type") == "object", (name, control)


def check():
    turns = [
        {"calls": [(CALL_ID, "spawn_agent", AGENT_ARGS)]},
        [CHILD_REPLY],
        [FINAL],
    ]
    with Chat(args=("--tools", "spawn_agent"), turns=turns, start=.08, gap=.06,
              cols=100, rows=30) as s:
        assert s.root.is_dir(), s.root
        s.send(PROMPT + "\r")
        s.expect("Allow")
        s.expect("y/n")
        visible = s.text
        # The approval shows the exact tool and its arguments.
        assert "Allow spawn_agent?" in visible, visible[-1200:]
        assert "Arguments:" in visible, visible[-1200:]
        for token in ('"agent_name"', '"developer"', '"prompt"',
                      '"Reply with CHILD_OK."', '"wait"', "60"):
            assert token in visible, (token, visible[-1200:])
        wait_requests(s, 1)
        check_tools(s.requests[0])
        assert s.requests[0]["messages"][-1] == {
            "role": "user", "content": PROMPT
        }, s.requests[0]["messages"]
        # Nothing may run the child before the user approves.
        s.read(.25)
        assert len(s.requests) == 1, (len(s.requests), s.requests, s.text[-900:])

        s.send("y")
        wait_requests(s, 3, timeout=10)
        initial, child, replay = s.requests
        assert not child.get("tools"), child.get("tools")
        assert child.get("model") == initial.get("model"), (child.get("model"), initial.get("model"))
        child_messages = child.get("messages", [])
        assert any(
            message.get("role") == "user"
            and AGENT_ARGS["prompt"] in (message.get("content") or "")
            for message in child_messages
        ), child_messages
        assert all(message.get("role") != "tool" for message in child_messages), child_messages

        check_tools(replay)
        messages = replay["messages"]
        assert messages[:-2] == initial["messages"], messages
        assistant, result = messages[-2:]
        assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 1, calls
        call = calls[0]
        assert call["id"] == CALL_ID, call
        assert call["type"] == "function", call
        assert call["function"]["name"] == "spawn_agent", call
        assert json.loads(call["function"]["arguments"]) == AGENT_ARGS, call
        assert result.get("tool_call_id") == CALL_ID, result
        assert CHILD_REPLY in (result.get("content") or ""), result
        assert [m for m in messages if m.get("role") == "user"] == [
            {"role": "user", "content": PROMPT}
        ], messages

        s.expect(FINAL, timeout=8)
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat spawn_agent prompts with args, runs tool-less child on same provider, replays result")
