#!/usr/bin/env python3
"""The pinned model-facing help is synchronous and restricted to eligible cells."""

import json

from ask_driver import Ask, tool
from cell_fixture import cell_receipt


def execute(args, code):
    with Ask(args=args, gap=0, turns=[
            [tool('help-cell', 'spawn_script', json.dumps({'code': code}))],
            ['Help checked.'],
    ]) as run:
        assert run.finish() == 0, (run.text, run.stderr)
        assert len(run.requests) == 2, run.requests
        receipt = cell_receipt(run.requests[1]['messages'][-1]['content'])
        assert receipt['status'] == 'completed', receipt
        return json.loads(receipt['output'])


result = execute(('@developer', '--yolo'), '''
let diagnostic;
try { swarm.help('unknown'); } catch (e) { diagnostic = String(e); }
return {overview: swarm.help(), empty: swarm.help(''), tools: swarm.help('tools'),
        examples: swarm.help('examples'), diagnostic, names: Object.keys(tools)};
''')
assert result['overview'] == result['empty']
assert result['overview'].startswith('# swarm.run\n\n')
assert 'Host concurrency: 50 swarm members at most' in result['overview']
assert 'Members cannot spawn children.' in result['overview']
assert 'await swarm.post' in result['overview'] and 'Named assignments take no `count`' in result['overview']
assert result['tools'].startswith('# Swarm tools\n\n')
assert 'ctx.state.count = (ctx.state.count ?? 0) + 1;' in result['tools']
assert result['examples'].startswith('# Swarm examples\n\n')
assert "question: 'Which inputs should be rejected?'" in result['examples']
assert result['diagnostic'] == (
    "Error: Unknown swarm help topic; use swarm.help(), swarm.help('tools'), or swarm.help('examples')."
)
assert 'swarm.run' not in result['names'], result['names']
assert execute(('--tools', 'spawn_script', '--yolo'), 'return {type: typeof swarm};') == {'type': 'undefined'}
