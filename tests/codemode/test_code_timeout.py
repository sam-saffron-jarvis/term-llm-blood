#!/usr/bin/env python3
"""An active QuickJS interruption reports Go's stack without committing state."""

import json

from ask_driver import Ask, tool
from cell_fixture import cell_receipt


def cell(call_id, code):
    return [tool(call_id, 'spawn_script', json.dumps({'code': code}))]


turns = [
    cell('sync-loop', 'while(true){}'),
    cell('async-loop', '''store("timeout-write", 1); await sleep(10);
function spin() { for (;;) {} }
spin();'''),
    cell('recovered', 'return load("timeout-write") === undefined ? 6 * 7 : "leaked state"'),
    ['Finished.'],
]
with Ask(args=('--tools', 'spawn_script', '--yolo'), turns=turns, gap=0) as run:
    assert run.finish() == 0, (run.text, run.stderr)
    assert len(run.requests) == len(turns)
    first, second, third = (cell_receipt(request['messages'][-1]['content']) for request in run.requests[1:])
    prefix = 'script_error: InternalError: interrupted\n'
    assert first['error'] == prefix + '    at <anonymous> (cell.js:1:1)\n    at run (prelude.js:193:5)\n', first
    assert second['error'] == prefix + '    at spin (cell.js:2:1)\n    at <anonymous> (cell.js:3:1)\n', second
    for receipt in (first, second):
        assert receipt['status'] == 'failed' and receipt['error_code'] == 'script_error', receipt
        assert receipt['state_committed'] is False, receipt
    assert third['status'] == 'completed' and third['output'] == '42', third
