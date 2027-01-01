#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_local.py ./term-llm."""

from chat_driver import Chat


with Chat(turns=[["Still chatting after code"]], gap=0) as s:
    # Manual /code runs locally, without --tools and without an HTTP request.
    s.send("/code return 123+234\r")
    s.expect("357")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # text() appends output; expected markers are not contiguous in the echoed source.
    s.send('/code text("LOC" + "AL_TXT")\r')
    s.expect("LOCAL_TXT")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    s.send('/code return "BACK" + "_OK"\r')
    s.expect("BACK_OK")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # Chat still works afterwards, and local code results never enter the prompt.
    s.send("after code\r")
    s.expect("Still chatting after code")
    assert len(s.requests) == 1, s.requests
    messages = s.requests[0]["messages"]
    assert messages[-1] == {"role": "user", "content": "after code"}, messages
    assert all(m["role"] != "code" for m in messages), messages
    prompt = "\n".join(str(m.get("content", "")) for m in messages)
    for local in ("357", "LOCAL_TXT", "BACK_OK"):
        assert local not in prompt, (local, messages)
    s.read(.1)

    s.send("/quit\r")
    assert s.finish(timeout=5) == 0, s.text
    assert len(s.requests) == 1, s.requests

print("OK: manual /code arithmetic and text stay local, then chat resumes")
