#!/usr/bin/env python3
"""A delegated ask runs the child's own profile for more than four tool rounds."""

import json

from ask_driver import Ask, tool

PROFILE = '.config/term-llm/agents/fixture-worker'
PROMPT = 'Perform the child fixture task.'
FILES = {
    ".config/term-llm/agents/fixture-manager/agent.yaml": (
        "name: fixture-manager\ntools: {enabled: [spawn_agent]}\n"
        "spawn: {allowed_agents: [fixture-worker]}\n"
    ),
    f'{PROFILE}/agent.yaml': (
        'name: fixture-worker\nmodel: ollama:worker-model\nmax_turns: 8\n'
        'tools: {enabled: [write_file]}\nagents_md: false\n'
    ),
    f'{PROFILE}/system.md': 'Child-only fixture instructions.\n',
}


def call(call_id, name, **arguments):
    return [tool(call_id, name, json.dumps(arguments))]


def offered(request):
    return {entry['function']['name'] for entry in request['tools']}


launch = call('launch', 'spawn_agent', agent_name='fixture-worker', prompt=PROMPT)
writes = [call(f'w{i}', 'write_file', path=f'check-{i}.txt', content=f'fixture {i}\n')
          for i in range(5)]
turns = [launch, *writes, ['Child finished.'], ['Parent finished.']]
with Ask(args=('@fixture-manager', '--yolo'), files=FILES, turns=turns, cwd='work', start=.02, gap=0) as run:
    assert run.finish(12) == 0, (run.text, run.stderr)
    assert 'Parent finished.' in run.text and len(run.requests) == len(turns), (run.text, [(r['model'], r['messages'][-1]['role'], r['messages'][-1].get('tool_call_id')) for r in run.requests])
    parent, child = run.requests[:2]
    assert parent['model'] == 'fixture' and child['model'] == 'worker-model', (parent, child)
    assert 'write_file' in offered(child) and offered(child) <= {'write_file', 'web_search', 'read_url'}, offered(child)
    assert 'Child-only fixture instructions.' in child['messages'][0]['content'], child['messages']
    assert child['messages'][-1] == {'role': 'user', 'content': PROMPT}, child['messages']
    for i in range(5):
        assert (run.root / 'work' / f'check-{i}.txt').read_text() == f'fixture {i}\n'
    receipts = [json.loads(m['content']) for m in run.requests[-1]['messages']
                if m['role'] == 'tool' and m.get('tool_call_id') == 'launch']
    assert len(receipts) == 1 and receipts[0]['status'] == 'completed', receipts
    assert receipts[0]['output'] == 'Child finished.', receipts

print('OK: child-specific profile, route and full turn allotment')
