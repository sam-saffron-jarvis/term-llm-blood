#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_switch.py /absolute/path/to/term-llm."""
import sys

from chat_session_fixture import Terminal
from opencode_fixture import OC, answer, msg, resp

turns = [
    ("glm-5.4", "low", "chat/completions", "Remember the orchard.", "Orchard noted.", answer),
    ("qwen4-max", "low", "messages/v1/messages", "What place?", "The orchard.", msg),
    ("gpt-6-luna", "high", "responses", "Where should we meet?", "Meet at the orchard.", resp),
]
selectors = [f"opencode-go:{model}-{effort}" for model, effort, *_ in turns]
with OC(sys.argv[1]) as f:
    f.catalog = {"data": [{"id": model} for model, *_ in turns]}
    f.turns = [events(reply) for _, _, _, _, reply, events in turns]
    args = [str(f.binary), "chat", "--no-session", "--tools", "none", "-p", selectors[0]]
    env = dict(f.env, TERM="xterm-256color", LC_ALL="C.UTF-8", NO_COLOR="1")
    tty = Terminal(f.binary, args, env, f.root, 30, 120)
    try:
        tty.expect_idle(timeout=30)
        for i, (selector, (_, _, _, prompt, reply, _)) in enumerate(zip(selectors, turns)):
            if i:
                tty.send(f"/model {selector}\r".encode())
                tty.expect(f"Switched model to {selector}", timeout=30)
                assert len(f.posts) == i, f.posts
            tty.send(f"{prompt}\r".encode())
            tty.expect_idle(timeout=30)
            assert reply in tty.screen(), tty.screen()
        tty.send(b"/quit\r")
        tty.finish(timeout=30)
    finally:
        tty.close()

    bearer = f"Bearer {f.token}"
    discovery = [r["headers"] for r in f.requests if r["path"] == "/_proxy/client/v2/providers"]
    assert discovery and all(h.get("authorization") == bearer and "x-api-key" not in h
                             for h in discovery), f.requests
    assert len(f.posts) == len(turns), f.posts
    history = []
    for post, (model, effort, path, prompt, reply, _) in zip(f.posts, turns):
        body, h = post["body"], post["headers"]
        assert post["path"] == f"/fixture/oc/{path}" and body["model"] == model, post
        assert h.get("x-opencode-client") == "term-llm" and h.get("x-opencode-session", "").strip(), h
        history.append(("user", prompt))
        if path == "messages/v1/messages":
            assert h.get("x-api-key") == f.token and "authorization" not in h, h
            assert h.get("anthropic-version") == "2023-06-01", h
            assert body["output_config"]["effort"] == effort, body
            expected = [(role, [{"type": "text", "text": text}]) for role, text in history]
        else:
            assert h.get("authorization") == bearer and "x-api-key" not in h, h
            actual_effort = body["reasoning"]["effort"] if path == "responses" else body["reasoning_effort"]
            assert actual_effort == effort, body
            expected = history
        messages = body["input"] if path == "responses" else body["messages"]
        assert [(m["role"], m["content"]) for m in messages
                if m["role"] not in ("system", "developer")] == expected, body
        history.append(("assistant", reply))
print("OK: PTY /model switches Chat → Messages → Responses with isolated auth and intact history")
