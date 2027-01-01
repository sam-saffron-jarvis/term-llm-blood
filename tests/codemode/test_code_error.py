#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_error.py ./term-llm."""

from chat_driver import Chat


with Chat(gap=0) as s:
    # A syntax error is shown locally and contains 'Error'; the source echo
    # must not be mistaken for the result.
    s.send("/code return (\r")
    s.expect("Error")
    assert len(s.requests) == 0, s.requests

    # A thrown Error is reported locally with its computed message (143 is
    # absent from the echoed source).
    s.send("/code throw new Error(String(11*13))\r")
    s.expect("143")
    assert len(s.requests) == 0, s.requests

    # The session recovers for a subsequent good snippet; its result is local.
    s.send("/code return 123+234\r")
    s.expect("357")
    assert len(s.requests) == 0, s.requests

    assert s.quit() == 0, s.text[-900:]
