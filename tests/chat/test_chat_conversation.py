#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_chat_conversation.py ./term-llm."""

from time import monotonic

from chat_driver import Chat


def message(role, content):
    return {"role": role, "content": content}


prompts = [
    "Remember the orchard.",
    "What did I ask you to remember?",
    "Start with the harbor instead.",
    "Now remember the library.",
    "Describe the current place.",
    "Describe it again.",
    "And what did we discuss?",
]
answers = [
    "Orchard noted.",
    "You said orchard.",
    "Harbor noted.",
    "Library noted.",
    "Quiet shelves.",
    "Rows of books.",
    "The library.",
]
system = 'Use "very short" replies.'
new_model = "conversation-model-v2"

with Chat(turns=[[answer] for answer in answers], gap=0) as s:
    def turn(index, *previous, command=None, instruction=None, model=None):
        if command is not None:
            s.send(command + "\r")
        s.send(prompts[index] + "\r")
        s.expect(answers[index])
        assert len(s.requests) == index + 1, s.requests
        request = s.requests[index]
        expected = [message("system", instruction or "You are a helpful assistant.")]
        for prior in previous:
            expected.extend((message("user", prompts[prior]),
                             message("assistant", answers[prior])))
        expected.append(message("user", prompts[index]))
        assert request["messages"] == expected, (index, request["messages"], expected)
        if model is not None:
            assert request["model"] == model, (index, request["model"], model)

        # A content delta can be painted before its immediately following DONE.
        # Drain that transition without relying on a particular status label.
        deadline = monotonic() + .15
        while (remaining := deadline - monotonic()) > 0:
            s.read(remaining)
        return request["model"]

    initial_model = turn(0)
    assert initial_model and initial_model != new_model, initial_model
    turn(1, 0, model=initial_model)
    turn(2, command="/clear", model=initial_model)
    turn(3, command="/new", model=initial_model)
    turn(4, 3, command=f"/system {system}", instruction=system, model=initial_model)
    # A local code row is not dialogue and must not shift subsequent pairs.
    # The test works whether this platform can run the cell or reports an error.
    s.send('/code return "display only"\r')
    turn(5, 3, 4, command=f"/model ollama:{new_model}", instruction=system, model=new_model)
    turn(6, 3, 4, 5, instruction=system, model=new_model)

    assert s.quit() == 0, s.text
    assert len(s.requests) == len(prompts), s.requests

print("OK: PTY chat sends exact conversation history, resets, and command overrides")
