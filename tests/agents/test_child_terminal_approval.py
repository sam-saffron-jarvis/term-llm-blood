#!/usr/bin/env python3
"""Managed children take exact-call consent only from their terminal parent."""

import base64
import json
import os
import signal

from ask_driver import Ask, tool
from chat_driver import Chat
from child_fixture import tool_result
from image_driver import PNG

FILES = {
    '.config/term-llm/agents/fixture-manager/agent.yaml': (
        'name: fixture-manager\ntools: {enabled: [spawn_agent]}\n'
        'spawn: {allowed_agents: [fixture-worker]}\n'
    ),
    '.config/term-llm/agents/fixture-worker/agent.yaml': (
        'name: fixture-worker\nmodel: ollama:worker-model\nmax_turns: 8\n'
        'tools: {enabled: [write_file, shell, view_image]}\nagents_md: false\n'
    ),
}
ASK = ('@fixture-manager', '--approval=prompt')
PROMPT = 'Carry out the fixture assignment.'
HEADER = 'y/n (Esc denies)'


def call(call_id, name, **args):
    return [tool(call_id, name, json.dumps(args))]


launch = call('launch', 'spawn_agent', agent_name='fixture-worker', prompt=PROMPT)
write_denied = call('denied', 'write_file', path='denied.txt', content='must stay absent')
write_allowed = call('allowed', 'write_file', path='allowed.txt', content='approved fixture')

with Ask(args=ASK, tty=True, cwd='work', files=FILES,
         turns=[launch, write_denied, write_allowed, ['Child finished.'], ['Parent finished.']],
         start=.02, gap=0, cols=100, rows=35) as ask:
    work = ask.root / 'work'
    ask.expect('Allow write_file?')
    ask.expect('denied.txt')
    ask.expect('Child "fixture-worker"')
    ask.expect(HEADER)
    assert not (work / 'denied.txt').exists()
    ask.send('\x1b')
    ask.expect('Allow write_file?')
    ask.expect('allowed.txt')
    ask.expect('Child "fixture-worker"')
    ask.expect(HEADER)
    assert not (work / 'allowed.txt').exists()
    ask.send('y')
    assert ask.finish(10) == 0, (ask.text, ask.stderr)
    assert not (work / 'denied.txt').exists()
    assert (work / 'allowed.txt').read_text() == 'approved fixture'
    assert 'denied' in tool_result(ask.requests[2], 'denied')
    assert 'Parent finished.' in ask.text

shell_declined = call('pasted', 'shell', command="printf pasted > pasted.txt")
shell_allowed = call('shell-allowed', 'shell', command="printf approved > shell-approved.txt")
with Ask(args=ASK, tty=True, cwd='work', files=FILES,
         turns=[launch, shell_declined, shell_allowed, ['Child finished.'], ['Parent finished.']],
         start=.02, gap=0, cols=100, rows=35) as ask:
    ask.expect('Allow shell?')
    ask.expect('pasted.txt')
    ask.expect(HEADER)
    ask.send('\x1b[200~y\x1b[201~')  # pasted text is not a decision
    ask.expect('Allow shell?')
    ask.expect('shell-approved.txt')
    ask.expect(HEADER)
    ask.send('y')
    assert ask.finish(10) == 0, (ask.text, ask.stderr)
    assert not (ask.root / 'work/pasted.txt').exists()
    assert (ask.root / 'work/shell-approved.txt').read_text() == 'approved'
    assert 'denied' in tool_result(ask.requests[2], 'pasted')

with Ask(args=ASK, cwd='work', files=FILES,
         turns=[launch, write_denied, ['Child finished.'], ['Parent finished.']], start=.02, gap=0) as ask:
    assert ask.finish(10) == 0, (ask.text, ask.stderr)
    assert not (ask.root / 'work/denied.txt').exists()
    assert 'interactive approval required' in tool_result(ask.requests[2], 'denied')

with Ask(args=(*ASK, '--timeout=2s'), tty=True, cwd='work', files=FILES,
         turns=[launch, write_denied, ['Child finished.'], ['Parent finished.']],
         start=.02, gap=0, cols=100, rows=35) as ask:
    ask.expect(HEADER)
    ask.finish(6)
    assert not (ask.root / 'work/denied.txt').exists()

with Ask(args=ASK, tty=True, cwd='work', files=FILES,
         turns=[launch, write_denied, ['Child finished.']], start=.02, gap=0, cols=100, rows=35) as ask:
    ask.expect(HEADER)
    os.kill(ask.pid, signal.SIGTERM)
    ask.finish(6)
    assert not (ask.root / 'work/denied.txt').exists()
    if len(ask.requests) > 2:
        assert 'denied' in tool_result(ask.requests[2], 'denied')

with Chat(args=('@developer', '--approval=prompt', '-p', 'ollama:fixture'), cwd='work', files=FILES,
          turns=[call('launch-chat', 'spawn_agent', agent_name='developer', prompt=PROMPT, model='ollama:worker-model'),
                 write_denied, write_allowed, ['Child finished.'], ['Parent finished.']],
          start=.02, gap=0, cols=100, rows=35) as chat:
    chat.send('Run my fixture.\r')
    chat.expect('Allow write_file?')
    chat.expect('denied.txt')
    chat.expect('Child "developer"')
    chat.expect(HEADER)
    chat.send('n')
    chat.expect('Allow write_file?')
    chat.expect('allowed.txt')
    chat.expect(HEADER)
    chat.send('y')
    chat.expect('Parent finished.')
    assert not (chat.root / 'work/denied.txt').exists()
    assert (chat.root / 'work/allowed.txt').read_text() == 'approved fixture'
    chat.quit()

with Ask(args=ASK, tty=True, cwd='work', files=FILES,
         turns=[launch, call('oversize', 'write_file', path='oversize.txt', content='x' * 9000),
                ['Child finished.'], ['Parent finished.']], start=.02, gap=0, cols=100, rows=35) as ask:
    assert ask.finish(10) == 0, (ask.text, ask.stderr)
    assert HEADER not in ask.text
    assert 'denied' in tool_result(ask.requests[2], 'oversize')
    assert not (ask.root / 'work/oversize.txt').exists()

with Ask(args=ASK, tty=True, cwd='work', files={**FILES, 'work/image.png': PNG},
         turns=[launch, call('image-denied', 'view_image', file_path='image.png'),
                call('image-allowed', 'view_image', file_path='image.png'),
                ['Child finished.'], ['Parent finished.']], start=.02, gap=0, cols=100, rows=35) as ask:
    ask.expect('Allow view_image?')
    ask.expect('image.png')
    ask.expect(HEADER)
    ask.send('n')
    ask.expect('Allow view_image?')
    ask.expect(HEADER)
    ask.send('y')
    assert ask.finish(10) == 0, (ask.text, ask.stderr)
    denied_replay, allowed_replay = ask.requests[2:4]
    assert 'denied' in tool_result(denied_replay, 'image-denied')
    assert 'data:image/' not in json.dumps(denied_replay)
    payload = 'data:image/png;base64,' + base64.b64encode(PNG).decode('ascii')
    assert json.dumps(allowed_replay).count(payload) == 1, allowed_replay['messages']

ROLE = ('@developer', '--approval=prompt', '-p', 'ollama:fixture')
team = call('team', 'spawn_script', max_wait=10, code=(
    "return await swarm.run({agents:[{agent:'developer',prompt:'Run worker fixture.',"
    "model:'ollama:worker-model'}],tools:[]});"
))
team_turns = [team, write_denied, write_allowed, ['Worker finished.'], ['Team finished.']]
for driver in (Ask, Chat):
    options = {'tty': True} if driver is Ask else {}
    with driver(args=ROLE, cwd='work', turns=team_turns, cols=100, rows=35, start=.02, gap=0, **options) as run:
        if driver is Chat:
            run.send('Run my team fixture.\r')
        run.expect('Allow write_file?')
        run.expect('Child "developer"')
        run.expect(HEADER)
        run.send('n')
        run.expect('Allow write_file?')
        run.expect('Child "developer"')
        run.expect(HEADER)
        run.send('y')
        run.expect('Team finished.')
        assert not (run.root / 'work/denied.txt').exists()
        assert (run.root / 'work/allowed.txt').read_text() == 'approved fixture'
        assert [request['model'] for request in run.requests] == [
            'fixture', 'worker-model', 'worker-model', 'worker-model', 'fixture'
        ]
        if driver is Chat:
            run.quit()
        else:
            assert run.finish(5) == 0

print('OK: ask/chat approve only exact supervised spawn and swarm member calls; refusal has no effect')
