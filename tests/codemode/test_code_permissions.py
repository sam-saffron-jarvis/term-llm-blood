#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_permissions.py ./term-llm."""

from chat_driver import Chat


# Harmless typeof probes: no Node globals, no network APIs, and no host tools
# are exposed to /code cells. The result marker is split so the echoed source
# can never satisfy the expectation.
PROBE = (
    'const names=["require","process","module","exports","global","Buffer",'
    '"__dirname","__filename","setImmediate","fetch","XMLHttpRequest",'
    '"WebSocket","EventSource","Deno"];'
    'const absent=names.every(k=>typeof globalThis[k]==="undefined");'
    'const empty=typeof tools==="object"&&tools!==null&&'
    'Object.getPrototypeOf(tools)===null&&Object.isFrozen(tools)&&'
    'Object.keys(tools).length===0&&typeof describeTools==="function"&&'
    '(await describeTools()).length===0;'
    'return absent&&empty?"PERM_"+"CLEAN":'
    '"PERM_BAD:"+names.filter(k=>typeof globalThis[k]!=="undefined").join(",")+":"+empty;'
)


with Chat(args=("--no-search",), turns=[["Still here"]], gap=0) as s:
    # Manual /code is local: no --tools needed, no HTTP request, no writes.
    s.send("/code " + PROBE + "\r")
    s.expect("PERM_CLEAN")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # The probe neither enables model tools nor leaks into a later prompt.
    s.send("permission follow-up\r")
    s.expect("Still here")
    assert len(s.requests) == 1, s.requests
    request = s.requests[0]
    assert not request.get("tools"), request

    messages = request["messages"]
    assert messages[-1].get("role") == "user", messages
    assert messages[-1].get("content") == "permission follow-up", messages
    assert all(m.get("role") in ("system", "user", "assistant") for m in messages), messages
    prompt = "\n".join(str(m.get("content", "")) for m in messages)
    for leaked in ("PERM_CLEAN", "PERM_BAD", "/code", "typeof", "XMLHttpRequest"):
        assert leaked not in prompt, (leaked, messages)

    s.send("/quit\r")
    assert s.finish(timeout=5) == 0, s.text[-900:]
    assert len(s.requests) == 1, s.requests

print("OK: /code exposes no Node/network globals or host tools and stays local")
