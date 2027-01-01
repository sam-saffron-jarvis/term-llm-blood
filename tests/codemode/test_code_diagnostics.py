#!/usr/bin/env python3
"""Preserve guest filenames and source line numbers in QuickJS diagnostics."""

import json
from ask_driver import Ask, tool
from cell_fixture import cell_receipt


CASES = [
    ('const a = 1;\nawait Promise.resolve();\nthrow Error(\'bad "quote"\');',
     'script_error: Error: bad "quote"', 'cell.js:3:7'),
    ('const a = 1;\nconst b = 2;\nconst = 3;', 'script_error: SyntaxError:', 'cell.js:3:'),
    ('throw null;', 'script_error: null', ''),
    ('text({x: undefined});', 'script_error: Error: invalid_json: unsupported or cyclic value', 'cell.js:1:'),
    ('store("x", new Date(0));', 'script_error: Error: invalid_json: not a JSON object', 'cell.js:1:'),
]

turns = [[tool(f'error_{i}', 'spawn_script', json.dumps({'code': src}))]
         for i, (src, _, _) in enumerate(CASES)]
turns.extend([[tool('globals', 'spawn_script', json.dumps({'code': '''
const text = 'global'; globalThis.text(text); return typeof globalThis.store;
'''}))], ['Diagnostics checked.']])

with Ask(args=('--tools', 'spawn_script', '--yolo'), gap=0, turns=turns) as ask:
    assert ask.finish() == 0 and 'Diagnostics checked.' in ask.text, (ask.text, ask.stderr)
    assert len(ask.requests) == len(turns), ask.requests
    for request, (_, prefix, location) in zip(ask.requests[1:], CASES):
        result = cell_receipt(request['messages'][-1]['content'])
        assert result['status'] == 'failed', result
        if location:
            assert result['error'].startswith(prefix), result
            assert location in result['error'].partition('\n')[2], result
        else:
            assert result['error'] == prefix, result
    result = cell_receipt(ask.requests[-1]['messages'][-1]['content'])
    assert result['status'] == 'completed' and result['output'] == 'global\nfunction', result
