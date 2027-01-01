#!/usr/bin/env python3
"""Bounded guest timers settle by completion, not by creation order."""

import json
from ask_driver import Ask, tool


ORDER = '''
let rejection;
try { await sleep(1001); } catch (e) { rejection = [e.code, e.message]; }
const settled = [];
for await (const r of settleInOrder([sleep(80), sleep(1.5)]))
  settled.push([r.index, r.value]);
return {settled, rejection};
'''


def call(name, code):
    return [tool(name, 'spawn_script', json.dumps({'code': code}))]


def result(request):
    content = request['messages'][-1]['content']
    try:
        info = json.loads(content)
    except json.JSONDecodeError:
        output, meta = content.rsplit('\n', 1)
        return json.loads(meta), output
    return info, info.get('output', '')


with Ask(args=('--tools', 'spawn_script', '--yolo'), gap=0,
         turns=[call('timers', ORDER), call('unawaited', "sleep(1000); store('bad', true)"),
                call('cap', 'await Promise.all(Array.from({length:65}, () => sleep(0)))'),
                ['Timers finished.']]) as ask:
    assert ask.finish() == 0 and 'Timers finished.' in ask.text, (ask.text, ask.stderr)
    assert len(ask.requests) == 4, ask.requests
    first, output = result(ask.requests[1])
    assert first['status'] == 'completed', first
    assert json.loads(output) == {
        'settled': [[1, None], [0, None]],
        'rejection': ['host_error', 'invalid_sleep: max 1000ms'],
    }, output
    missed, _ = result(ask.requests[2])
    assert missed['status'] == 'failed', missed
    assert missed['error'] == 'unawaited_calls: external effects may still be running', missed
    cap, _ = result(ask.requests[3])
    assert cap['status'] == 'failed' and cap['error'] == 'call_limit', cap
