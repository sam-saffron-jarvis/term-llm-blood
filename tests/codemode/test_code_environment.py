#!/usr/bin/env python3
"""Exercise guest state semantics in consecutive isolated cells."""

import json
from ask_driver import Ask, tool


CASES = [
    ('''const x={n:1}; store('x',x); x.n=99; load('x').n++;
       store('nullable',null);
       return Object.getPrototypeOf(load('x'))===null && load('x').n===2 && load('nullable')===null;''', 'true'),
    ('''const x=load('x'); const wasNull=load('nullable')===null; x.n++;
       store('nullable',undefined);
       return wasNull && load('x')===x && x.n===3 && load('nullable')===undefined;''', 'true'),
    # A loaded snapshot object can change locally, but without an explicit
    # store that key does not belong to this cell's committed write set.
    ("return load('x').n===2 && load('nullable')===undefined;", 'true'),
]

turns = [[tool(f'cell_{i}', 'spawn_script', json.dumps({'code': code}))]
         for i, (code, _) in enumerate(CASES)] + [['State checked.']]
with Ask(args=('--tools', 'spawn_script', '--yolo'), gap=0, turns=turns) as ask:
    assert ask.finish() == 0 and 'State checked.' in ask.text, (ask.text, ask.stderr)
    assert len(ask.requests) == len(turns), ask.requests
    for request, (_, expected) in zip(ask.requests[1:], CASES):
        content = request['messages'][-1]['content']
        try:
            meta = json.loads(content)
        except json.JSONDecodeError:
            output, metadata = content.rsplit('\n', 1)
            meta = json.loads(metadata)
        else:
            output = meta['output']
        assert meta['status'] == 'completed' and output == expected, (meta, output)
