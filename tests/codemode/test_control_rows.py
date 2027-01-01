#!/usr/bin/env python3
"""An observed unknown cell is shown with its ID and observation, not as a running call."""


from chat_driver import Chat
from cell_fixture import cell_receipt


with Chat(args=('--tools', 'spawn_script'), cols=100, gap=0, turns=[
        {'calls': [('find', 'wait_script', {'cell_id': 's999', 'max_wait': 0})]},
        ['No such cell.'],
]) as s:
    s.send('Check an unknown cell.\r')
    s.expect('No such cell.')
    receipt = cell_receipt(s.requests[1]['messages'][-1]['content'])
    assert receipt['status'] == 'unknown', receipt
    assert f"● ▸ wait_script · s999 · {receipt['status']}" in s.text, s.text
    assert s.quit() == 0, s.text
