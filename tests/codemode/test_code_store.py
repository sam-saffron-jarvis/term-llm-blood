#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_store.py ./term-llm."""

from chat_driver import Chat


# All markers are built at runtime in JS so the echoed command never contains
# the string we expect from the result. No model request is needed or allowed.
with Chat(turns=[], gap=0) as s:
    # Store a value in one manual /code cell.
    s.send("/code store('k', 40+2); text('stored-'+'value')\r")
    s.expect('stored-value')

    # The next cell loads the committed value from chat state: 42 + 1 = 43.
    s.send("/code text(load('k')+1)\r")
    s.expect('43')

    # A cell that stores then throws must fail and leave no committed writes.
    s.send("/code store('k', 90+9); throw new (globalThis['Err'+'or'])('roll-'+'back')\r")
    s.expect('roll-back')
    assert 'Error' in s.text, s.text[-900:]

    # The previous key is intact (42), not the rolled-back 99.
    s.send("/code text(load('k') === 42 ? 'kept'+'-after-rollback' : 'leaked'+'-state')\r")
    s.expect('kept-after-rollback')
    assert 'leaked-state' not in s.text, s.text[-900:]

    # /new clears chat state, so the key is gone for the next cell.
    s.send('/new\r')
    s.send("/code text(load('k') === undefined ? 'cleared'+'-state' : 'stale'+'-state')\r")
    s.expect('cleared-state')
    assert 'stale-state' not in s.text, s.text[-900:]

    # Manual /code cells are local and never hit the model endpoint.
    assert len(s.requests) == 0, s.requests
    assert s.quit() == 0, s.text[-900:]

print('OK: /code state persists across cells, rolls back on throw, and clears on /new')
