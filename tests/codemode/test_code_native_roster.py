#!/usr/bin/env python3
"""Exercise the native Code Mode capability ceiling and exact request cap."""

import json

from ask_driver import Ask, tool


DEVELOPER = [
    'cancel_agent', 'continue_agent', 'edit_file', 'glob', 'grep', 'image_generate',
    'list_agents', 'read_file', 'read_url', 'shell', 'show_media', 'spawn_agent',
    'update_plan', 'view_image', 'wait_agent', 'web_search', 'write_file',
]


def cell(call_id, code):
    return tool(call_id, 'spawn_script', json.dumps({'code': code}))


def receipt(ask, request):
    content = ask.requests[request]['messages'][-1]['content']
    text, wire = content.rsplit('\n', 1)
    return text, json.loads(wire)


def roster_and_order():
    code = '''
const names = Object.keys(tools);
const [schema] = await describeTools(['read_file']);
const reads = await Promise.all([tools.read_file({path:'b.txt'}), tools.read_file({path:'a.txt'})]);
const plan = await tools.update_plan({plan:[{step:'Check files',status:'completed'}]});
return {names, descriptor: Object.keys(schema).sort(), reads: reads.map(x => x.text),
        replyKeys: Object.keys(reads[0]), plan: plan.isError};
'''
    with Ask(args=('@developer', '--yolo'), gap=0, files={'a.txt': 'alpha\n', 'b.txt': 'beta\n'},
             turns=[[cell('roster', code)], ['done']]) as ask:
        assert ask.finish() == 0, (ask.text, ask.stderr)
        output, meta = receipt(ask, 1)
        assert meta['status'] == 'completed', meta
        data = json.loads(output)
        assert data['names'] == DEVELOPER, data
        assert data['descriptor'] == ['description', 'inputSchema', 'name', 'outputSchema', 'returns', 'schema_hash'], data
        assert 'beta' in data['reads'][0] and 'alpha' in data['reads'][1], data
        assert data['replyKeys'] == ['isError', 'text', 'timedOut'], data
        assert data['plan'] is False, data


def exact_budget():
    loop = '''
for (let i=0; i < LIMIT; i++) {
  const r = await tools.read_file({path:'a.txt'});
  if (r.isError || r.timedOut) throw Error(r.text);
}
return 'all reads returned';
'''
    with Ask(args=('--tools', 'read_file,spawn_script', '--yolo'), gap=0, files={'a.txt': 'alpha\n'},
             turns=[[cell('within', loop.replace('LIMIT', '64'))],
                    [cell('excess', loop.replace('LIMIT', '65'))], ['done']]) as ask:
        assert ask.finish() == 0, (ask.text, ask.stderr)
        output, first = receipt(ask, 1)
        assert first['status'] == 'completed' and output == 'all reads returned', first
        _, second = receipt(ask, 2)
        assert second['status'] == 'failed' and 'call_limit' in second.get('error', ''), second
        assert all(len(result['calls']) == 64 for result in [first, second]), (first, second)


if __name__ == '__main__':
    roster_and_order()
    exact_budget()
