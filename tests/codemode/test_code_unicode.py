#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_unicode.py ./term-llm."""

from chat_driver import Chat


with Chat(turns=[["Unicode reply"]], gap=0) as s:
    # JS unicode escapes and emoji are emitted as real UTF-8, not raw escapes.
    # Expected markers use escapes/concatenation absent from the echoed source.
    s.send('/code return "A\\u{1F680}B\\u00e9C"\r')
    s.expect("A\U0001F680B\u00e9C")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # Surrogate-pair and BMP escapes decode to emoji + text, while an escaped
    # backslash stays literal in the output.
    s.send(
        '/code return "\\uD83D\\uDE00" + "|" + "\\u0041" + "|" + "\\\\u0041"\r'
    )
    s.expect("\U0001F600|A|")
    s.expect("\\u0041")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # Store an emoji/escaped unicode string, then read it back on the next cell.
    s.send(
        '/code store(\'uni\', "\\u{1F642} caf\\u00e9"); return \'ST\'+\'ORED\'\r'
    )
    s.expect("STORED")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    s.send("/code return load('uni')\r")
    s.expect("\U0001F642 caf\u00e9")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # The next model turn carries unicode input safely; local code state and
    # outputs never enter the prompt, and code state survives the model turn.
    s.send("unicode turn \U0001F600 caf\u00e9\r")
    s.expect("Unicode reply")
    assert len(s.requests) == 1, s.requests
    messages = s.requests[0]["messages"]
    assert messages[-1] == {
        "role": "user",
        "content": "unicode turn \U0001F600 caf\u00e9",
    }, messages
    assert all(m["role"] in ("system", "user", "assistant") for m in messages), messages
    prompt = "\n".join(str(m.get("content", "")) for m in messages)
    for local in ("STORED", "\U0001F642", "load('uni')", "/code"):
        assert local not in prompt, (local, messages)
    s.read(.1)

    s.send('/code return "S:" + load(\'uni\')\r')
    s.expect("S:\U0001F642 caf\u00e9")
    assert len(s.requests) == 1, s.requests

    s.send("/quit\r")
    assert s.finish(timeout=5) == 0, s.text

print("OK: /code unicode escapes/emoji display and next-turn chat/state remain safe")
