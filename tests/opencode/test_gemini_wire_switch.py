#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_switch.py /absolute/path/to/term-llm."""
import sys

from chat_session_fixture import Terminal
from opencode_fixture import OC, answer, gem, msg

turns = [
    ("qwen4-max", "messages/v1/messages", "Remember the orchard.", "Orchard noted.", msg),
    ("gemini-4-argon", "gemini/models/gemini-4-argon:streamGenerateContent?alt=sse",
     "What place?", "The orchard.", gem),
    ("glm-5.4", "chat/completions", "Where should we meet?", "Meet at the orchard.", answer),
]
with OC(sys.argv[1]) as f:
    f.catalog = {"data": [{"id": model} for model, *_ in turns]}
    f.turns = [events(reply) for _, _, _, reply, events in turns]
    args = [str(f.binary), "chat", "--no-session", "--tools", "none",
            "-p", "opencode-go:qwen4-max-low"]
    tty = Terminal(f.binary, args, dict(f.env, TERM="xterm-256color"), f.root, 30, 120)
    try:
        tty.expect_idle(timeout=30)
        for i, (model, _, prompt, reply, _) in enumerate(turns):
            if i:
                selector = f"opencode-go:{model}-low"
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
    auth_keys = ("authorization", "x-api-key", "x-goog-api-key", "anthropic-version")
    discovery = [r["headers"] for r in f.requests if r["path"] == "/_proxy/client/v2/providers"]
    assert discovery, f.requests
    assert all(tuple(h.get(k) for k in auth_keys) == (bearer, None, None, None)
               for h in discovery), discovery
    assert len(f.posts) == len(turns), f.posts
    history = []
    for i, (post, (model, path, prompt, reply, _)) in enumerate(zip(f.posts, turns)):
        body, h = post["body"], post["headers"]
        assert post["path"] == f"/fixture/oc/{path}", post
        assert h.get("x-opencode-client") == "term-llm" and h.get("x-opencode-session", "").strip(), h
        auth = ((None, f.token, None, "2023-06-01"),
                (bearer, None, f.token, None), (bearer, None, None, None))[i]
        assert tuple(h.get(k) for k in auth_keys) == auth, h
        history.append(("user", prompt))
        if i == 1:
            assert "model" not in body and "messages" not in body, body
            expected = [{"role": "model" if role == "assistant" else role, "parts": [{"text": text}]}
                        for role, text in history]
            assert body["contents"] == expected, body
        else:
            assert body["model"] == model, body
            expected = [(role, text if i else [{"type": "text", "text": text}]) for role, text in history]
            assert [(m["role"], m["content"]) for m in body["messages"]
                    if m["role"] not in ("system", "developer")] == expected, body
        history.append(("assistant", reply))
print("OK: PTY /model switches Qwen → Argon → GLM with isolated auth and intact history")
