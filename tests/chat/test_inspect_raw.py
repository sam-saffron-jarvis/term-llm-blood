#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_raw.py ./term-llm."""

from time import monotonic

from chat_driver import Chat


MARKDOWN = "Status is **bold** here."
RENDERED = "Status is bold here."


def wait_for(session, predicate, *, since=0, timeout=6):
    deadline = monotonic() + timeout
    while True:
        text = session.text[since:]
        if predicate(text):
            return text
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise AssertionError(text[-1200:])
        session.read(min(0.025, remaining))


with Chat(turns=[[MARKDOWN]], gap=0.05) as s:
    s.send("show status\r")
    s.expect(RENDERED)
    assert "**bold**" not in s.text, s.text[-600:]
    assert len(s.requests) == 1, s.requests

    # /transcript renders Markdown rather than exposing its source.
    opened = len(s.text)
    s.send("/transcript\r")
    wait_for(s, lambda text: "Transcript" in text and "bold" in text, since=opened)
    s.read(0.15)
    panel = s.text[opened:]
    assert "**bold**" not in panel, ("transcript rendered raw markers", panel[-600:])
    assert len(s.requests) == 1, ("opening transcript used transport", s.requests)

    # r switches the transcript to literal Markdown, preserving exact markers.
    raw_from = len(s.text)
    s.send("r")
    wait_for(s, lambda text: "**bold**" in text, since=raw_from)
    s.read(0.15)
    raw = s.text[raw_from:]
    assert "Status is **bold** here." in raw, raw[-600:]
    assert len(s.requests) == 1, ("raw toggle used transport", s.requests)

    # r again restores rendered Markdown without contacting the model.
    rendered_from = len(s.text)
    s.send("r")
    wait_for(s, lambda text: "bold" in text and "**bold**" not in text,
             since=rendered_from)
    s.read(0.15)
    rendered = s.text[rendered_from:]
    assert "**bold**" not in rendered, ("raw view did not toggle back", rendered[-600:])
    assert "Status is bold here." in rendered, rendered[-600:]
    assert len(s.requests) == 1, ("rendered toggle used transport", s.requests)

print("OK: transcript r toggles literal Markdown with exact markers and no transport")
