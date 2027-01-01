#!/usr/bin/env python3
"""Regression for guest settlement order, text separation and diagnostics."""

import json
from ask_driver import Ask, tool


ORDER = r'''
const resolvers = [];
const promises = [0, 1, 2].map(() => new Promise(r => resolvers.push(r)));
const settled = settleInOrder(promises);
resolvers[2]('c'); resolvers[0]('a'); resolvers[1]('b');
const out = [];
for await (const r of settled) out.push([r.index, r.status, r.value]);
for await (const r of settleInOrder([])) throw Error('empty iterator emitted');
text('head\n'); text(''); text('\ntail');
return out;
'''
DENIED = '''
if (!Object.keys(tools).includes('read_file') || 'write_file' in tools ||
    tools.then !== undefined || tools.constructor !== undefined)
  throw Error('registry changed');
const missing = tools.write_file;
try { missing({path: 'denied.txt', content: 'unexpected write'}); }
catch (e) {
  if (e.code !== 'unknown_tool' || e.message !== 'unknown_tool: write_file; use Object.keys(tools) to list available tools and describeTools to inspect their arguments')
    throw e;
  text('partial');
  throw {toString(){return 'original'}, get stack(){throw Error('secondary')}};
}
throw Error('missing capability did not throw');
'''


def receipt(message):
    # Go also delivers code-cell output as text before the metadata JSON.
    content = message['content']
    try:
        info = json.loads(content)
    except json.JSONDecodeError:
        output, meta = content.rsplit('\n', 1)
        return json.loads(meta), output
    return info, info['output']


with Ask(args=('--tools', 'spawn_script,read_file', '--yolo'), gap=0,
         turns=[[tool('order', 'spawn_script', json.dumps({'code': ORDER}))],
                [tool('denied', 'spawn_script', json.dumps({'code': DENIED}))],
                ['Scripts finished.']]) as ask:
    assert ask.finish() == 0 and 'Scripts finished.' in ask.text, (ask.text, ask.stderr)
    assert len(ask.requests) == 3, ask.requests
    first, output = receipt(ask.requests[1]['messages'][-1])
    assert first['status'] == 'completed', first
    assert output == 'head\n\ntail\n[[2,"fulfilled","c"],[0,"fulfilled","a"],[1,"fulfilled","b"]]', output
    second, output = receipt(ask.requests[2]['messages'][-1])
    assert second['status'] == 'failed' and second['error'] == 'script_error: original', second
    assert output == 'partial', output
    assert not (ask.root / 'denied.txt').exists()
