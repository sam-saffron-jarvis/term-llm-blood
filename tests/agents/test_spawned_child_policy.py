#!/usr/bin/env python3
"""Managed child questions, lifecycle exposure, and depth follow pinned Go."""

import json

from ask_driver import Ask, tool

FAMILY = {'spawn_agent', 'wait_agent', 'list_agents', 'continue_agent', 'cancel_agent'}
GUIDANCE = 'Put any questions for the user in your final result for the parent to handle.'
HINT = 'For swarms or large batches of agents, prefer swarm.run() via spawn_script.'


def call(name, call_id, **args):
    return [tool(call_id, name, json.dumps(args))]


def definitions(request):
    return {row['function']['name']: row['function'] for row in request['tools']}


def system(request):
    return next(m['content'] for m in request['messages'] if m['role'] == 'system')


def result(request, call_id):
    return next(m['content'] for m in request['messages'] if m.get('tool_call_id') == call_id)


# Go runner_child_policy.go excludes ask_user by provenance; the inherited
# depth budget is enforced by SpawnAgentTool without hiding lifecycle tools.
manager = '.config/term-llm/agents/test-manager/agent.yaml'
files = {manager: 'name: test-manager\ntools: {enabled: [ask_user, spawn_agent, spawn_script]}\n'
                  'spawn: {max_depth: 1}\n'}
turns = [
    call('spawn_agent', 'launch', agent_name='developer', prompt='Do the child task.'),
    call('spawn_agent', 'blocked', agent_name='developer', prompt='Do not launch this grandchild.'),
    ['Child finished.'],
    ['Parent finished.'],
]
with Ask(args=('@test-manager', '--yolo'), turns=turns, files=files, start=.01, gap=0, cwd='work') as run:
    assert run.finish(12) == 0, (run.text, run.stderr)
    assert len(run.requests) == len(turns), run.requests
    parent, child, child_after_denial, _ = run.requests
    assert 'ask_user' in definitions(parent)
    assert HINT in definitions(parent)['spawn_agent']['description']
    assert FAMILY <= definitions(child).keys() and 'ask_user' not in definitions(child)
    assert HINT not in definitions(child)['spawn_agent']['description']
    assert system(child).endswith(GUIDANCE) and GUIDANCE not in system(parent)
    assert 'spawn depth budget exhausted' in result(child_after_denial, 'blocked')
    assert all(not any(m['role'] == 'user' and 'Do not launch this grandchild.' in m['content']
                       for m in req['messages']) for req in run.requests)


# Spending one level per launch is independent of the grandchild's profile.
turns = [
    call('spawn_agent', 'launch', agent_name='test-manager', prompt='Run exactly one nested agent.'),
    call('spawn_agent', 'nested', agent_name='developer', prompt='Do the nested task.'),
    call('spawn_agent', 'blocked', agent_name='developer', prompt='Do not launch a fourth process.'),
    ['Nested finished.'],
    ['Child finished.'],
    ['Parent finished.'],
]
with Ask(args=('@test-manager', '--yolo'), turns=turns,
         files={manager: files[manager].replace('max_depth: 1', 'max_depth: 2')},
         start=.01, gap=0, cwd='work') as run:
    assert run.finish(12) == 0 and 'Parent finished.' in run.text, (run.text, run.stderr)
    assert len(run.requests) == len(turns), run.requests
    _, child, grandchild, grandchild_after_denial, _, _ = run.requests
    assert HINT in definitions(child)['spawn_agent']['description']
    assert HINT not in definitions(grandchild)['spawn_agent']['description']
    assert 'spawn depth budget exhausted' in result(grandchild_after_denial, 'blocked')
    assert all(not any(m['role'] == 'user' and 'Do not launch a fourth process.' in m['content']
                       for m in req['messages']) for req in run.requests)


# Go runtime/spawn_request.go marks swarm members DisableDelegation even
# with a positive parent budget. They still have the requested board tools.
plan = {'agents': [{'agent': 'developer', 'prompt': 'Do the member task.'}]}
turns = [
    call('spawn_script', 'team', code=f'return await swarm.run({json.dumps(plan)});'),
    call('spawn_agent', 'blocked', agent_name='developer', prompt='Do not launch this grandchild.'),
    ['Member finished.'],
    ['Parent finished.'],
]
with Ask(args=('@test-manager', '--yolo'), turns=turns, files=files, start=.01, gap=0, cwd='work') as run:
    assert run.finish(12) == 0 and 'Parent finished.' in run.text, (run.text, run.stderr)
    assert len(run.requests) == len(turns), run.requests
    _, member, member_after_denial, _ = run.requests
    names = definitions(member).keys()
    assert not (names & (FAMILY | {'ask_user'})), names
    assert list(names)[-2:] == ['board_read', 'board_post'], names
    prompt = system(member)
    assert '\n\nYour swarm name is w01' in prompt and prompt.endswith('\n\n' + GUIDANCE), prompt
    assert 'blocked' in [m.get('tool_call_id') for m in member_after_denial['messages']]
    assert all(not any(m['role'] == 'user' and 'Do not launch this grandchild.' in m['content']
                       for m in req['messages']) for req in run.requests)

print('OK: managed child tool and prompt policy, eligible hints, and exhausted depth')
